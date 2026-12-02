"""kubusd command line.

    kubusd run             the daemon (systemd), on the configured output driver
    kubusd sim             the same daemon rendering to the terminal (V4)
    kubusd smoke           hardware smoke test: every output in turn
    kubusd keygen          print a new PAYLOAD_KEY
    kubusd reset-counters  forget the replay counters (see README)

All but keygen take --config <env file>; without it the environment is used.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time

log = logging.getLogger("kubusd")

EXIT_CONFIG = 2  # the unit does not restart on this status


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )


class ConfigError(Exception):
    pass


def _load_cfg(args):
    from kubusd.config import Config

    try:
        cfg = Config.from_env(args.config, required=args.config is not None)
        cfg.validate()
    except ValueError as e:
        raise ConfigError(str(e)) from None
    return cfg


def render_loop(engine, sign, output, frame_rate: int, stop: threading.Event,
                notifier, clock=time.monotonic) -> None:
    """Render frames at a steady rate until `stop` is set.

    Reports READY after the first frame and feeds the watchdog from here, so
    systemd supervises the thing that matters: frames being rendered (V17).
    """
    interval = 1.0 / frame_rate
    next_frame = clock()
    last_ping = float("-inf")
    ready = False
    failures = 0
    while not stop.is_set():
        now = clock()
        try:
            output.show(engine.render(now), sign.frame(now), now)
        except Exception:  # noqa: BLE001 - nothing may end the loop
            failures += 1
            if failures <= 5 or failures % 1000 == 0:
                log.exception("frame failed (%d so far)", failures)
        else:
            if not ready:
                ready = True
                notifier.ready("rendering")
            if (notifier.watchdog_interval is not None
                    and now - last_ping >= notifier.watchdog_interval):
                last_ping = now
                notifier.watchdog()
        next_frame += interval
        delay = next_frame - clock()
        if delay < -interval:
            next_frame = clock()  # fell behind: drop frames, do not catch up
        elif delay > 0:
            stop.wait(delay)


def _serve(args, driver: str | None) -> int:
    from kubusd.controller import Controller
    from kubusd.db import DB
    from kubusd.engine import Engine
    from kubusd.mqtt import MqttLink, StatusReporter
    from kubusd.notify import Notifier
    from kubusd.output import make_output
    from kubusd.scheduler import SignControl
    from shared.version import release_version

    cfg = _load_cfg(args)
    _setup_logging(cfg.log_level)
    for warning in cfg.warnings:
        log.warning(warning)
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())

    version = release_version()
    notifier = Notifier()
    db = DB(cfg.sqlite_path)
    engine = Engine()
    sign = SignControl(cfg.tzinfo)
    output = make_output(cfg, driver)
    controller = Controller(cfg, db, engine, sign, version=version)
    controller.restore()
    link = MqttLink(cfg, controller.handle)
    reporter = StatusReporter(link, controller, output, db, cfg.status_interval)
    controller.on_change = reporter.request
    link.on_connected = reporter.request
    try:
        link.start()
        reporter.start()
        log.info("kubusd %s running: driver %s, %d fps, topics %s/#", version,
                 output.driver.name, cfg.frame_rate, cfg.mqtt_topic_prefix)
        render_loop(engine, sign, output, cfg.frame_rate, stop, notifier)
    finally:
        notifier.stopping()
        stop.set()
        reporter.stop()
        reporter.join(2)
        try:
            reporter.publish(stopping=True)  # tell the console we are going
        except Exception:  # noqa: BLE001
            pass
        link.stop()
        output.close()  # all outputs off
        db.close()
        log.info("kubusd stopped")
    return 0


def cmd_run(args) -> int:
    return _serve(args, None)


def cmd_sim(args) -> int:
    return _serve(args, "sim")


def cmd_smoke(args) -> int:
    """Light each PWM channel and each sign output in turn (V12)."""
    from kubusd.output import NUM_PWM, NUM_SIGN, make_output

    cfg = _load_cfg(args)
    _setup_logging("INFO")
    for warning in cfg.warnings:
        log.warning(warning)
    output = make_output(cfg, guard=False)
    names = ("red", "green", "blue")
    try:
        for channel in range(NUM_PWM):
            cube, color = divmod(channel, 3)
            colors = [[0.0, 0.0, 0.0] for _ in range(NUM_PWM // 3)]
            colors[cube][color] = 1.0
            if not output.show(colors, [False] * NUM_SIGN):
                log.error("smoke test failed: %s", output.last_error)
                return 1
            log.info("cube %d %s", cube, names[color])
            time.sleep(args.hold)
        for index in range(NUM_SIGN):
            sign = [i == index for i in range(NUM_SIGN)]
            if not output.show([[0.0, 0.0, 0.0]] * (NUM_PWM // 3), sign):
                log.error("smoke test failed: %s", output.last_error)
                return 1
            log.info("sign output %d", index)
            time.sleep(args.hold)
        log.info("smoke test done: %d PWM channels and %d sign outputs driven "
                 "through %s", NUM_PWM, NUM_SIGN, output.driver.name)
        return 0
    finally:
        output.close()


def cmd_keygen(args) -> int:
    from shared.crypto import new_key

    print(new_key())
    return 0


def cmd_reset_counters(args) -> int:
    from kubusd.db import DB

    cfg = _load_cfg(args)
    db = DB(cfg.sqlite_path)
    try:
        if not db.persistent:
            print("kubusd: the database could not be opened", file=sys.stderr)
            return 1
        print(f"forgot {db.reset_counters()} replay counter(s); restart kubusd")
        return 0
    finally:
        db.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="kubusd", description="Lichtfabriek Pi daemon")
    sub = parser.add_subparsers(dest="cmd", required=True)
    commands = {"run": cmd_run, "sim": cmd_sim, "smoke": cmd_smoke,
                "keygen": cmd_keygen, "reset-counters": cmd_reset_counters}
    for name, func in commands.items():
        p = sub.add_parser(name, help=(func.__doc__ or "").split("\n")[0] or None)
        p.set_defaults(func=func)
        if name != "keygen":
            p.add_argument("--config", "-c", default=None,
                           help="env file (default: the environment)")
        if name == "smoke":
            p.add_argument("--hold", type=float, default=0.4,
                           help="seconds per output (default 0.4)")
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as e:
        # say what is wrong; the unit does not restart on this exit status
        print(f"kubusd: configuration error: {e}", file=sys.stderr)
        return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
