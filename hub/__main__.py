"""Command line: python -m hub setup | init | serve | token | doctor | add-script | update | install-updater | backup | watchdog | fix-deps | models bench"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import config as cfg
from .auth import hash_token


def cmd_init(args) -> int:
    path = Path(args.config) if args.config else cfg.default_path()
    if path.exists() and not args.force:
        print(f"{path} already exists. Use --force to replace it (this changes your token).")
        return 1
    roots = {}
    for item in args.root or []:
        name, sep, folder = item.partition("=")
        if not sep or not folder:
            print(f"--root needs name=folder, got '{item}'.")
            return 1
        if not Path(folder).expanduser().is_dir():
            print(f"Folder not found: {folder}")
            return 1
        roots[name] = str(Path(folder).expanduser())
    config, token = cfg.make(roots or None)
    if args.jarvis_dir:
        jarvis = Path(args.jarvis_dir).expanduser()
        if not (jarvis / "jarvis.py").is_file():
            print(f"No jarvis.py in {jarvis}. Point --jarvis-dir at your jarvis-voice-assistant folder.")
            return 1
        config.jarvis_dir = str(jarvis)
    if args.model:
        config.chat_model = args.model
    for folder in (config.notes_dir, config.inbox_dir):
        Path(folder).mkdir(parents=True, exist_ok=True)
    cfg.save(config, path)
    print(f"Wrote {path}\n")
    print("Your login token (shown once, copy it now):\n")
    print(f"    {token}\n")
    print("Shared folders:")
    for name, folder in config.roots.items():
        print(f"    {name}: {folder}")
    print("\nNext: python -m hub doctor      then      python -m hub serve")
    return 0


def cmd_token(args) -> int:
    path = Path(args.config) if args.config else cfg.default_path()
    config = cfg.load(path)
    token = secrets.token_urlsafe(24)
    config.token_hash = hash_token(token)
    config.session_secret = secrets.token_bytes(32)  # logs every phone out
    cfg.save(config, path)
    print(f"New token (shown once):\n\n    {token}\n\nEvery phone is logged out. Restart the hub.")
    return 0


SCRIPT_NAME_RE = cfg.SCRIPT_NAME_RE


def cmd_add_script(args) -> int:
    """Save a quick button into hub.json. Buttons are hand-edited on purpose (never through the API): this is
    the owner-run command on the laptop."""
    if not SCRIPT_NAME_RE.match(args.name or ""):
        print("The name must be 1-40 characters: lowercase letters, digits, - or _ (for example warp_connect).")
        return 1
    argv = list(args.argv or [])
    if not argv or not all(isinstance(a, str) and a and "\0" not in a for a in argv):
        print("Give the program after --, for example:  python -m hub add-script NAME --label \"Label\" -- program.exe arg")
        return 1
    path = Path(args.config) if args.config else cfg.default_path()
    try:
        config = cfg.load(path)
    except cfg.ConfigError as exc:
        print(exc)
        return 1
    label = (args.label or args.name).strip() or args.name
    replaced = cfg.set_script(config, args.name, label, argv)
    cfg.save(config, path)
    print(f"{'Replaced' if replaced else 'Saved'} quick button '{args.name}' in {path}:")
    print(f"    label: {label}")
    print(f"    runs:  {json.dumps(argv)}")
    print("Restart the hub (or wait for the next start) for it to appear.")
    return 0


def _ensure_std_streams() -> None:
    """pythonw (the scheduled task) has no console: sys.stdout/stderr are None, and uvicorn's log setup crashes on None.isatty()."""
    import os
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def cmd_serve(args) -> int:
    _ensure_std_streams()
    import uvicorn

    from .server import create_app
    path = Path(args.config) if args.config else cfg.default_path()
    config = cfg.load(path)
    import logging

    from . import consolelog, provchain
    from . import providers as providers_mod
    consolelog.enable(config.data_path() / consolelog.FILE_NAME)

    class _ToConsole(logging.Handler):          # warnings and errors from the hub's own code, with their cause
        def emit(self, record):
            consolelog.say(f"{record.levelname} {record.name}: {record.getMessage()}")
    logging.getLogger("hub").addHandler(_ToConsole(level=logging.WARNING))
    try:
        from .tts import TTS
        engine = TTS(config).settings()["engine"]
    except Exception:  # noqa: BLE001 - the banner must never stop the hub
        engine = "browser"
    try:
        rows = provchain.diagnose(config)
        default = providers_mod.resolve_default(config)
    except Exception:  # noqa: BLE001
        rows, default = [], "local"
    for text in consolelog.banner_lines(config, path, tts_engine=engine, provider_rows=rows,
                                        default_provider=providers_mod.LABELS.get(default, default)):
        consolelog.say(text)
    uvicorn.run(create_app(config, config_path=path), host=config.host, port=config.port, log_level="info")
    return 0


def cmd_doctor(args) -> int:
    path = Path(args.config) if args.config else cfg.default_path()
    ok = True

    def line(good: bool | None, text: str):
        print(f"[{'ok' if good else ('--' if good is None else 'FIX')}] {text}")

    try:
        config = cfg.load(path)
        line(True, f"config {path}")
    except cfg.ConfigError as exc:
        line(False, str(exc))
        return 1
    for name, folder in config.roots.items():
        good = Path(folder).is_dir()
        ok &= good
        line(good, f"folder {name}: {folder}")
    try:
        with urllib.request.urlopen(config.ollama_host + "/api/tags", timeout=2) as resp:
            models = [m["model"] for m in json.load(resp)["models"]]
        line(True, f"Ollama running, models: {', '.join(models) or 'none'}")
        if config.chat_model not in models:
            ok = False
            line(False, f"chat model '{config.chat_model}' missing: ollama pull {config.chat_model}")
        tool_model = (config.local_tool_model or "").strip()
        if tool_model:
            have = tool_model in models or f"{tool_model}:latest" in models
            line(have, f"tool model '{tool_model}' " + ("installed (used for tool turns)" if have
                 else f"missing: ollama pull {tool_model}"))
    except Exception:  # noqa: BLE001 - slow, down, or garbage answer: never crash the doctor
        line(None, "Ollama not reachable (start the Ollama app). Needed for Explain/Ask and tags.")
    try:
        import faster_whisper  # noqa: F401
        line(True, "faster-whisper installed (voice notes)")
    except ImportError:
        ok = False
        line(False, "faster-whisper missing: run scripts\\setup-all.ps1 (or python -m hub fix-deps)")
    from . import providers as providers_mod
    avail = providers_mod.availability(config)
    ready = [avail[k]["label"] for k in ("claude", "claude_login", "gemini") if avail[k]["ready"]]
    from . import cliprov as cliprov_mod
    ready += [e["label"] for e in cliprov_mod.ready_entries(config) if e["ready"]]
    if ready:
        line(True, "AI ready: Local model, " + ", ".join(ready)
             + f" (default: {providers_mod.LABELS.get(providers_mod.resolve_default(config), 'local')})")
    else:
        line(None, "AI: only the local model. Optional: python -m hub setup --only ai (Gemini key or Claude login)")
    line(None, f"router: {'on' if config.router_enabled else 'off'} (auto: tools via Gemini; chit-chat local only if router_local_chat); "
               f"tool failover to Gemini: {'on' if config.tool_failover else 'off'}")
    for name, argv in config.shell_table().items():
        found = shutil.which(argv[0]) is not None
        line(found or None, f"shell {name}: {argv[0]}" + ("" if found else " (not found)"))
    if sys.platform == "win32":
        try:
            import winpty  # noqa: F401
            line(True, "pywinpty installed (Windows terminal)")
        except ImportError:
            ok = False
            line(False, "pywinpty missing: run scripts\\setup-all.ps1 (or pip install pywinpty)")
    line(shutil.which("tailscale") is not None or None,
         "tailscale found" if shutil.which("tailscale")
         else "tailscale not found: needed for HTTPS and remote access (tailscale.com/download)")
    from . import doctor_checks as dc
    probe = dc.Probe()
    extra: list[tuple] = []
    for fn in (lambda: dc.check_git(probe), lambda: dc.check_hub_running(probe, config.port),
               lambda: dc.check_tailscale_serve(probe), lambda: dc.check_pip(probe)):
        try:
            extra.append(fn())
        except Exception:  # noqa: BLE001 - never crash the doctor
            extra.append((None, "a check could not run"))
    try:
        extra += dc.check_requirements(probe)
    except Exception:  # noqa: BLE001
        extra.append((None, "requirements: could not check"))
    for fn in (dc.check_voice, dc.check_playwright):
        try:
            extra.append(fn())
        except Exception:  # noqa: BLE001
            extra.append((None, "a check could not run"))
    try:
        extra += dc.check_cli_tools(probe)
    except Exception:  # noqa: BLE001
        extra.append((None, "tool checks could not run"))
    extra += dc.wizard_lines(path)
    extra += dc.check_wake(config)
    for good, text in extra:
        if good is False:
            ok = False
        line(good, text)
    return 0 if ok else 1


def cmd_fix_deps(args) -> int:
    """Install the requirements through this interpreter (never pip.exe, which Windows Application Control may block)."""
    import subprocess
    from . import updater
    root = updater.repo_root()
    argv = [sys.executable, "-m", "pip", "install"]
    for name in ("requirements.txt", "requirements-voice.txt", "requirements-work.txt", "requirements-laptop.txt",
                 "requirements-extra.txt", "requirements-screen.txt"):
        if (root / name).is_file():
            argv += ["-r", name]
    print("Running: " + " ".join(argv))
    try:
        rc = subprocess.run(argv, cwd=str(root)).returncode
    except OSError as exc:
        print(f"Could not start Python's pip ({type(exc).__name__}).")
        return 1
    print("Dependencies are installed." if rc == 0 else "pip failed. If Windows blocked it, ask for the Application Control rule, or try: python -m pip --version")
    return rc


def cmd_voice(args) -> int:
    """python -m hub voice [--download en_US-lessac-low]: which laptop voice is ready, and fetch one Piper voice (owner-run)."""
    import time as _time
    from . import tts as tts_mod
    path = Path(args.config) if args.config else cfg.default_path()
    try:
        config = cfg.load(path)
    except cfg.ConfigError as exc:
        print(exc)
        return 1
    svc = tts_mod.TTS(config)
    if args.download:
        if svc._piper_base() is None:
            print("Piper itself is not installed, so a voice would not be used yet. Run scripts\\setup-all.ps1 first.")
            return 1
        if any(m.stem == args.download for m in svc._piper_models()):
            print(f"Voice {args.download} is already downloaded.")
        else:
            try:
                svc.start_download(args.download)
            except tts_mod.TTSError as exc:
                print(exc)
                return 1
            while svc.job.get("state") == "running":
                _time.sleep(1)
            print(svc.job.get("message", ""))
            if svc.job.get("state") != "done":
                return 1
    engines = {e["id"]: e for e in svc.engine_status()}
    print("Laptop voice: " + ", ".join(f"{k}={'ready' if v['available'] else 'not ready'}" for k, v in engines.items() if k != "command"))
    print(f"Voice used by default: {svc.settings()['engine']}")
    return 0


def cmd_update(args) -> int:
    from . import updater
    path = Path(args.config) if args.config else cfg.default_path()
    return updater.Updater(updater.repo_root(), updater.log_path_for(path), config_path=path).run(restart=args.restart)


def cmd_install_updater(args) -> int:
    from .setup_wizard import Wizard, step_updater
    path = Path(args.config) if args.config else cfg.default_path()
    w = Wizard(path)
    result = w.report("updater", step_updater(w))
    return 1 if result.status == "fail" else 0


def cmd_backup(args) -> int:
    from . import backup
    return backup.run(args)


def cmd_watchdog(args) -> int:
    from . import watchdog
    return watchdog.run(args)


def cmd_setup(args) -> int:
    from .setup_wizard import run_setup
    return run_setup(args)


def cmd_models(args) -> int:
    """python -m hub models bench [--models a,b] [--only puzzle,json] [--think auto|on|off] [--timeout S]"""
    from . import models as models_mod
    path = Path(args.config) if args.config else cfg.default_path()
    try:
        config = cfg.load(path)
    except cfg.ConfigError as exc:
        print(exc)
        return 1
    split = lambda v: [x.strip() for x in v.split(",") if x.strip()] if v else None  # noqa: E731
    return models_mod.bench_cli(config, split(args.models), split(args.only), args.think, args.timeout)


# `python -m hub all-on`: every feature switch that is off on a new install, turned on in one go.
# Each one is something the hub prepares or shows; nothing here sends, submits or acts on its own without a tap.
ALL_ON = (
    "router_local_chat", "council_allow_claude", "autopilot_enabled", "wake_laptop_enabled", "opps_enabled",
    "oppsources_enabled", "triage_ai", "devto_cadence_enabled", "devto_stats_enabled", "alerts_speak_on_laptop",
    "alerts_ai", "asana_enabled", "dictation_enabled", "dictation_use_clipboard", "dictation_newline",
    "dictation_assistant_commands", "presence_laptop_toasts", "tailor_ai", "answerbank_embeddings", "networking_ai",
    "interviews_ai", "companyintel_ai", "replies_ai",
)
# Switches that let the AI act without asking, record other people, or send work mail to a cloud AI.
# all-on leaves them alone unless they are named with --also.
ASK_FIRST = (
    "full_control", "computeruse_enabled", "computeruse_allow_unattended", "computeruse_keep_shots",
    "formfill_enabled", "meetings_enabled", "meetings_keep_audio", "gmail_company_ai_allowed",
)


def cmd_all_on(args) -> int:
    path = Path(args.config) if args.config else cfg.default_path()
    try:
        config = cfg.load(path)
    except cfg.ConfigError as exc:
        print(exc)
        return 1
    also = [x.strip() for x in (args.also or "").split(",") if x.strip()]
    unknown = [x for x in also if x not in ASK_FIRST]
    if unknown:
        print(f"--also takes only: {', '.join(ASK_FIRST)} (not {', '.join(unknown)})")
        return 1
    changed = []
    for key in (*ALL_ON, *also):
        if hasattr(config, key) and getattr(config, key) is not True:
            setattr(config, key, True)
            changed.append(key)
    if changed:
        cfg.save(config, path)
    for key in changed:
        print(f"[on] {key}")
    if not changed:
        print("Nothing to change: every switch was already on.")
    left = [k for k in ASK_FIRST if getattr(config, k, None) is not True]
    if left:
        print("Still off (they act without asking, record people or send work mail out): " + ", ".join(left))
        print("Turn any of them on with: python -m hub all-on --also NAME[,NAME]")
    if changed:
        print("Restart the hub so it uses the new settings.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m hub", description=__doc__)
    parser.add_argument("--config", help="path to hub.json (default ~/.laptop-hub/hub.json)")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="create the config and your login token")
    init.add_argument("--root", action="append", metavar="NAME=FOLDER",
                      help="a folder to share, e.g. --root study=C:\\Users\\me\\notes (repeatable)")
    init.add_argument("--jarvis-dir", metavar="FOLDER", help="your jarvis-voice-assistant folder (optional)")
    init.add_argument("--model", help="local chat model for Explain/Ask (default qwen3:4b)")
    init.add_argument("--force", action="store_true")
    setup = sub.add_parser("setup", help="interactive one-command setup: Jarvis, Gmail, Asana, calendar, push, auto-start")
    setup.add_argument("--only", metavar="STEPS", help="comma list of steps: jarvis,gmail,asana,calendar,chat,ai,gemini,phone,name,warp,autostart,updater,backup,watchdog "
                       "(e.g. --only gmail,calendar)")
    setup.add_argument("--check", action="store_true", help="only test what is already configured; change nothing")
    setup.add_argument("--all", action="store_true", help="no questions: set up the updater, watchdog and backup tasks in one go")
    upd = sub.add_parser("update", help="pull the latest code from GitHub (and restart the hub with --restart)")
    upd.add_argument("--restart", action="store_true", help="after a successful pull, restart the LaptopHub scheduled task")
    sub.add_parser("install-updater", help="Windows: add the 'Update REDLINE' phone button (scheduled task LaptopHubUpdate)")
    bk = sub.add_parser("backup", help="zip settings, data, notes and inbox (keeps the last 8); --restore ZIP puts one back")
    bk.add_argument("--to", metavar="DIR", help="folder for the zip (default: backup_dir or Documents\\REDLINE-backups)")
    bk.add_argument("--restore", metavar="ZIP", help="restore a backup zip (asks you to type RESTORE first)")
    wd = sub.add_parser("watchdog", help="check the hub and Tailscale, repair them, push to the phone if needed")
    wd.add_argument("--once", action="store_true", help="one pass then exit (what the scheduled task uses)")
    sub.add_parser("fix-deps", help="install every requirements*.txt through python -m pip (scripts\\setup-all.ps1 does this and more)")
    mdl = sub.add_parser("models", help="local models: `models bench` times each installed model on your laptop")
    mdl.add_argument("action", choices=["bench"])
    mdl.add_argument("--models", help="comma list of installed model names (default: all installed, except embedding models)")
    mdl.add_argument("--only", help="comma list of prompts: puzzle,summary,json (default: all three)")
    mdl.add_argument("--think", choices=["auto", "on", "off"], default="auto", help="auto = the model's own default")
    mdl.add_argument("--timeout", type=float, default=600.0, help="seconds allowed per prompt (default 600)")
    vc = sub.add_parser("voice", help="show which laptop voice is ready; --download VOICE fetches one Piper voice")
    vc.add_argument("--download", metavar="VOICE", help="a Piper voice id such as en_US-lessac-low (tens of megabytes, from huggingface.co)")
    sub.add_parser("serve", help="start the hub")
    sub.add_parser("token", help="make a new login token and log all phones out")
    sub.add_parser("doctor", help="check that everything the hub needs is in place")
    allon = sub.add_parser("all-on", help="turn on every feature switch that is off by default (the risky ones only with --also)")
    allon.add_argument("--also", metavar="NAMES", help="comma list of extra switches to turn on: " + ", ".join(ASK_FIRST))
    add = sub.add_parser("add-script", help="save a quick button: add-script NAME --label \"Label\" -- PROGRAM ARGS")
    add.add_argument("name", help="lowercase letters, digits, - and _ (for example warp_connect)")
    add.add_argument("--label", help="the text on the button")
    # Everything after a bare "--" is the program and its arguments, untouched by option parsing.
    argv = list(sys.argv[1:] if argv is None else argv)
    tail: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, tail = argv[:cut], argv[cut + 1:]
    args = parser.parse_args(argv)
    if args.command == "add-script":
        args.argv = tail
    return {"init": cmd_init, "serve": cmd_serve, "token": cmd_token, "doctor": cmd_doctor,
            "add-script": cmd_add_script, "setup": cmd_setup, "update": cmd_update,
            "install-updater": cmd_install_updater, "backup": cmd_backup, "watchdog": cmd_watchdog, "fix-deps": cmd_fix_deps, "voice": cmd_voice,
            "models": cmd_models, "all-on": cmd_all_on}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
