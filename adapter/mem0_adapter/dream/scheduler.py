"""Scheduler document generation and checked OS command adapters."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from mem0_adapter import platforms

TASK_NAME = r"\Mem0CompanionDream"
SYSTEMD_NAME = "mem0-companion-dream"
LAUNCHD_LABEL = "com.mem0companion.dream"
CRON_MARKER = "# mem0-companion-dream"


def _time(cfg) -> str:
    value = str((getattr(cfg, "dream", {}) or {}).get("schedule_local_time", "02:30"))
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise ValueError("dream.schedule_local_time must use HH:MM") from exc
    return parsed.strftime("%H:%M")


def _xml(value) -> str:
    return escape(str(value), {'"': "&quot;"})


def _adapter_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def _windows_python(cfg) -> str:
    configured = str(cfg.python_exe or "")
    if not configured:
        return "pythonw.exe"
    candidate = Path(configured).with_name("pythonw.exe")
    return str(candidate if candidate.is_file() else configured)


def windows_task_xml(cfg) -> str:
    arguments = (
        f'-m mem0_adapter dream run --trigger scheduled --data-dir "{cfg.data_dir}"'
    )
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><CalendarTrigger><StartBoundary>2026-01-01T{_xml(_time(cfg))}:00</StartBoundary><Enabled>true</Enabled><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay><StartWhenAvailable>true</StartWhenAvailable></CalendarTrigger></Triggers>
  <Settings><ExecutionTimeLimit>PT15M</ExecutionTimeLimit><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><Priority>7</Priority></Settings>
  <Actions><Exec><Command>{_xml(_windows_python(cfg))}</Command><Arguments>{_xml(arguments)}</Arguments><WorkingDirectory>{_xml(_adapter_dir())}</WorkingDirectory></Exec></Actions>
</Task>"""


def systemd_service(cfg) -> str:
    command = (
        f"{shlex.quote(str(cfg.python_exe))} -m mem0_adapter dream run "
        f"--trigger scheduled --data-dir {shlex.quote(str(cfg.data_dir))}"
    )
    return f"""[Unit]
Description=Mem0 Companion Dream
[Service]
Type=oneshot
ExecStart={command}
WorkingDirectory={shlex.quote(str(_adapter_dir()))}
Nice=10
"""


def systemd_timer(cfg) -> str:
    return f"""[Unit]
Description=Mem0 Companion Dream timer
[Timer]
OnCalendar=*-*-* {_time(cfg)}:00
Persistent=true
[Install]
WantedBy=timers.target
"""


def _calendar_interval(cfg) -> dict[str, int]:
    value = datetime.strptime(_time(cfg), "%H:%M")
    return {"Hour": value.hour, "Minute": value.minute}


def launchd_plist(cfg) -> str:
    arguments = [
        str(cfg.python_exe), "-m", "mem0_adapter", "dream", "run",
        "--trigger", "scheduled", "--data-dir", str(cfg.data_dir),
    ]
    argument_xml = "".join(f"<string>{_xml(value)}</string>" for value in arguments)
    interval = _calendar_interval(cfg)
    interval_xml = (
        f"<key>Hour</key><integer>{interval['Hour']}</integer>"
        f"<key>Minute</key><integer>{interval['Minute']}</integer>"
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>Label</key><string>{LAUNCHD_LABEL}</string>
<key>ProgramArguments</key><array>{argument_xml}</array>
<key>WorkingDirectory</key><string>{_xml(_adapter_dir())}</string>
<key>StartCalendarInterval</key><dict>{interval_xml}</dict>
</dict></plist>"""


def _run(command: list[str], *, input_text: str | None = None):
    kwargs = {"check": False, "capture_output": True, **platforms.no_window_kwargs()}
    if input_text is not None:
        kwargs.update(input=input_text, text=True)
    try:
        return subprocess.run(command, **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        return exc


def _failed(result) -> bool:
    return result is None or isinstance(result, BaseException) or getattr(result, "returncode", 1) != 0


def _detail(result) -> str:
    if isinstance(result, BaseException):
        return str(result)
    if result is None:
        return "command did not run"
    stderr = getattr(result, "stderr", b"") or b""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    return str(stderr).strip() or f"exit code {getattr(result, 'returncode', 'unknown')}"


def _error(operation: str, platform: str, result, cfg) -> dict:
    return {
        "status": "error", "operation": operation, "platform": platform,
        "data_dir": str(cfg.data_dir), "error": _detail(result),
    }


def _not_found(result) -> bool:
    if isinstance(result, BaseException) or result is None:
        return False
    text = _detail(result).lower()
    return any(value in text for value in (
        "not found", "no such", "could not find", "not loaded", "does not exist",
        "cannot find", "unable to find", "no crontab for",
    ))


def _already_loaded(result) -> bool:
    if isinstance(result, BaseException) or result is None:
        return False
    text = _detail(result).lower()
    return "already loaded" in text or "service already exists" in text


def _home(home) -> Path:
    return Path(home) if home is not None else Path.home()


def _platform(platform: str | None) -> str:
    if platform is not None:
        return platform
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _write(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding=encoding)


def _cron_command(cfg) -> str:
    return (
        f"{shlex.quote(str(cfg.python_exe))} -m mem0_adapter dream run "
        f"--trigger scheduled --data-dir {shlex.quote(str(cfg.data_dir))}"
    )


def _cron_schedule(cfg) -> str:
    interval = _calendar_interval(cfg)
    return f"{interval['Minute']} {interval['Hour']} * * *"


def _cron_output(result) -> str:
    output = getattr(result, "stdout", "") or ""
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    return str(output)


def _cron_lines(result) -> list[str] | None:
    if isinstance(result, BaseException):
        return None
    if _failed(result):
        return [] if _not_found(result) else None
    return [line for line in _cron_output(result).splitlines() if CRON_MARKER not in line]


def _install_cron(cfg) -> str | dict:
    current = _run(["crontab", "-l"])
    lines = _cron_lines(current)
    if lines is None:
        return _error("install", "linux", current, cfg)
    lines.append(f"{_cron_schedule(cfg)} {_cron_command(cfg)} {CRON_MARKER}")
    result = _run(["crontab", "-"], input_text="\n".join(lines) + "\n")
    return _error("install", "linux", result, cfg) if _failed(result) else "installed"


def _status_cron(cfg) -> str | dict:
    result = _run(["crontab", "-l"])
    if isinstance(result, BaseException):
        return _error("status", "linux", result, cfg)
    if _failed(result):
        return "not-installed" if _not_found(result) else _error("status", "linux", result, cfg)
    return "installed" if CRON_MARKER in _cron_output(result) else "not-installed"


def _uninstall_cron(cfg) -> str | dict:
    current = _run(["crontab", "-l"])
    lines = _cron_lines(current)
    if lines is None:
        return _error("uninstall", "linux", current, cfg)
    if CRON_MARKER not in _cron_output(current):
        return "uninstalled"
    result = _run(["crontab", "-"], input_text="\n".join(lines) + ("\n" if lines else ""))
    return _error("uninstall", "linux", result, cfg) if _failed(result) else "uninstalled"


def _systemd_paths(home) -> tuple[Path, Path]:
    directory = _home(home) / ".config" / "systemd" / "user"
    return directory / f"{SYSTEMD_NAME}.service", directory / f"{SYSTEMD_NAME}.timer"


def _launchd_path(home) -> Path:
    return _home(home) / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _remove_files(paths) -> None:
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _domain() -> str:
    return f"gui/{os.getuid() if hasattr(os, 'getuid') else os.getpid()}"


def _schedule_error(operation: str, platform: str, cfg):
    try:
        _time(cfg)
    except ValueError as exc:
        return _error(operation, platform, exc, cfg)
    return None


def install(cfg, *, platform: str | None = None, home=None) -> str | dict:
    platform = _platform(platform)
    schedule_error = _schedule_error("install", platform, cfg)
    if schedule_error:
        return schedule_error
    try:
        if platform == "windows":
            path = Path(cfg.shared_dir) / "dream" / "task.xml"
            _write(path, windows_task_xml(cfg), encoding="utf-16")
            result = _run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(path), "/F"])
            return _error("install", platform, result, cfg) if _failed(result) else "installed"
        if platform == "linux":
            service, timer = _systemd_paths(home)
            _write(service, systemd_service(cfg))
            _write(timer, systemd_timer(cfg))
            for command in (
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", f"{SYSTEMD_NAME}.timer"],
            ):
                result = _run(command)
                if isinstance(result, FileNotFoundError) or _not_found(result):
                    _remove_files((service, timer))
                    return _install_cron(cfg)
                if _failed(result):
                    return _error("install", platform, result, cfg)
            return "installed"
        if platform == "macos":
            path = _launchd_path(home)
            _write(path, launchd_plist(cfg))
            result = _run(["launchctl", "bootstrap", _domain(), str(path)])
            if _failed(result):
                if not _already_loaded(result):
                    return _error("install", platform, result, cfg)
                bootout = _run(["launchctl", "bootout", _domain(), LAUNCHD_LABEL])
                if _failed(bootout) and not _not_found(bootout):
                    return _error("install", platform, bootout, cfg)
                result = _run(["launchctl", "bootstrap", _domain(), str(path)])
            return _error("install", platform, result, cfg) if _failed(result) else "installed"
        return _error("install", platform, ValueError("unsupported platform"), cfg)
    except (OSError, ValueError) as exc:
        return _error("install", platform, exc, cfg)


def status(cfg, *, platform: str | None = None, home=None) -> str | dict:
    platform = _platform(platform)
    schedule_error = _schedule_error("status", platform, cfg)
    if schedule_error:
        return schedule_error
    if platform == "linux":
        result = _run(["systemctl", "--user", "status", f"{SYSTEMD_NAME}.timer"])
        if isinstance(result, FileNotFoundError):
            return _status_cron(cfg)
    elif platform == "windows":
        result = _run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"])
    elif platform == "macos":
        result = _run(["launchctl", "print", f"{_domain()}/{LAUNCHD_LABEL}"])
    else:
        return _error("status", platform, ValueError("unsupported platform"), cfg)
    if not _failed(result):
        return "installed"
    if platform == "linux" and _not_found(result):
        return _status_cron(cfg)
    if _not_found(result):
        return "not-installed"
    return _error("status", platform, result, cfg)


def uninstall(cfg, *, platform: str | None = None, home=None) -> str | dict:
    platform = _platform(platform)
    schedule_error = _schedule_error("uninstall", platform, cfg)
    if schedule_error:
        return schedule_error
    try:
        if platform == "windows":
            result = _run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
        elif platform == "linux":
            result = _run(["systemctl", "--user", "disable", "--now", f"{SYSTEMD_NAME}.timer"])
            if isinstance(result, FileNotFoundError):
                _remove_files(_systemd_paths(home))
                return _uninstall_cron(cfg)
            if _failed(result) and not _not_found(result):
                return _error("uninstall", platform, result, cfg)
            _remove_files(_systemd_paths(home))
            if _failed(result):
                cron_result = _uninstall_cron(cfg)
                if isinstance(cron_result, dict):
                    return cron_result
            return "uninstalled"
        elif platform == "macos":
            result = _run(["launchctl", "remove", f"{_domain()}/{LAUNCHD_LABEL}"])
            if _failed(result) and not _not_found(result):
                return _error("uninstall", platform, result, cfg)
            _remove_files((_launchd_path(home),))
            return "uninstalled"
        else:
            return _error("uninstall", platform, ValueError("unsupported platform"), cfg)
        if _failed(result) and not _not_found(result):
            return _error("uninstall", platform, result, cfg)
        return "uninstalled"
    except (OSError, ValueError) as exc:
        return _error("uninstall", platform, exc, cfg)


__all__ = [
    "windows_task_xml", "systemd_service", "systemd_timer", "launchd_plist",
    "install", "status", "uninstall",
]
