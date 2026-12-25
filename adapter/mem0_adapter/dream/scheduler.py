"""Pure scheduler document generation and mocked OS command adapters."""
from __future__ import annotations

import subprocess
from pathlib import Path

TASK_NAME = r"\Mem0CompanionDream"


def _time(cfg) -> str:
    return str((getattr(cfg, "dream", {}) or {}).get("schedule_local_time", "02:30"))


def windows_task_xml(cfg) -> str:
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2">
  <Triggers><CalendarTrigger><StartBoundary>2026-01-01T{_time(cfg)}:00</StartBoundary><Enabled>true</Enabled><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay><StartWhenAvailable>true</StartWhenAvailable></CalendarTrigger></Triggers>
  <Settings><ExecutionTimeLimit>PT15M</ExecutionTimeLimit><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><Priority>7</Priority></Settings>
  <Actions><Exec><Command>pythonw.exe</Command><Arguments>-m mem0_adapter dream run --trigger scheduled --data-dir &quot;{cfg.data_dir}&quot;</Arguments><WorkingDirectory>{Path(__file__).resolve().parents[2]}</WorkingDirectory></Exec></Actions>
</Task>"""


def systemd_service(cfg) -> str:
    return f"""[Unit]
Description=Mem0 Companion Dream
[Service]
Type=oneshot
ExecStart={cfg.python_exe} -m mem0_adapter dream run --trigger scheduled --data-dir {cfg.data_dir}
WorkingDirectory={Path(__file__).resolve().parents[2]}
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


def launchd_plist(cfg) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>Label</key><string>com.mem0companion.dream</string>
<key>ProgramArguments</key><array><string>{cfg.python_exe}</string><string>-m</string><string>mem0_adapter</string><string>dream</string><string>run</string><string>--trigger</string><string>scheduled</string></array>
<key>StartCalendarInterval</key><string>{_time(cfg)}:00</string>
</dict></plist>"""


def _run(command: list[str]) -> None:
    subprocess.run(command, check=False, capture_output=True)


def install(cfg, *, platform: str = "windows") -> str:
    if platform == "windows":
        path = Path(cfg.shared_dir) / "dream" / "task.xml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(windows_task_xml(cfg), encoding="utf-8")
        _run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(path), "/F"])
    elif platform == "linux":
        _run(["systemctl", "--user", "daemon-reload"])
        _run(["systemctl", "--user", "enable", "--now", "mem0-companion-dream.timer"])
    else:
        _run(["launchctl", "bootstrap", "gui/" + str(__import__("os").getuid()), str(Path(cfg.shared_dir) / "dream" / "job.plist")])
    return "installed"


def status(cfg, *, platform: str = "windows") -> str:
    if platform == "windows":
        _run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"])
    elif platform == "linux":
        _run(["systemctl", "--user", "status", "mem0-companion-dream.timer"])
    else:
        _run(["launchctl", "print", "gui/" + str(__import__("os").getuid()) + "/com.mem0companion.dream"])
    return "installed"


def uninstall(cfg, *, platform: str = "windows") -> str:
    if platform == "windows":
        _run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    elif platform == "linux":
        _run(["systemctl", "--user", "disable", "--now", "mem0-companion-dream.timer"])
    else:
        _run(["launchctl", "remove", "gui/" + str(__import__("os").getuid()) + "/com.mem0companion.dream"])
    return "uninstalled"


__all__ = [
    "windows_task_xml", "systemd_service", "systemd_timer", "launchd_plist",
    "install", "status", "uninstall",
]
