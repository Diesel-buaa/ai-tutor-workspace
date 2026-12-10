"""自动将 workbuddy-wecom-exporter 技能包安装至本机 WorkBuddy / CodeBuddy 技能目录。"""

from __future__ import annotations

import shutil
from pathlib import Path


def install_skill() -> list[Path]:
    project_root = Path(__file__).resolve().parent.parent
    skill_src = project_root / "skills" / "workbuddy-wecom-exporter"
    home = Path.home()

    installed_paths: list[Path] = []
    candidate_roots = [
        home / ".workbuddy" / "skills",
        home / ".codebuddy" / "skills",
    ]

    for root in candidate_roots:
        try:
            root.mkdir(parents=True, exist_ok=True)
            dest = root / "workbuddy-wecom-exporter"
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(skill_src, dest)
            installed_paths.append(dest)
        except OSError as exc:
            print(f"[提示] 跳过目录 {root}: {exc}")

    return installed_paths


if __name__ == "__main__":
    paths = install_skill()
    for p in paths:
        print(f"[成功] 已安装 WorkBuddy 导出技能至: {p}")
