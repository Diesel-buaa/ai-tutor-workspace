"""
构建原生无黑框 Windows 桌面软件 (.exe + 高清低饱和应用图标 + 桌面快捷方式)

产物：
1. src/web/static/favicon.ico        — 低饱和雾霾蓝灰圆角图标（同时用于 exe 图标与窗口标题栏图标）
2. 数理伴学私教AI工作台.exe          — 原生 Windows GUI 可执行程序（无任何黑色命令行框，支持直接拖到桌面双击运行）
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ICON_OUT = PROJECT_ROOT / "src" / "web" / "static" / "favicon.ico"
EXE_OUT = PROJECT_ROOT / "数理伴学私教AI工作台.exe"
CSC_PATH = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


def generate_minimalist_icon(out_path: Path) -> Path:
    """绘制 4x 超采样抗锯齿的 Codex / Antigravity 风格极简深灰墨色几何桌面图标"""
    canvas_size = 1024
    img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 外层圆角矩形：克制石墨深灰 #1F1F24 + 细微高光边 #34343D
    pad = 64
    draw.rounded_rectangle(
        [pad, pad, canvas_size - pad, canvas_size - pad],
        radius=224,
        fill=(31, 31, 36, 255),
        outline=(54, 54, 62, 255),
        width=10,
    )

    # 中心极简三层菱形几何线条（与左侧栏顶标一致）
    cx = canvas_size // 2
    stroke = (242, 242, 240, 255)
    muted_stroke = (176, 176, 184, 255)
    w = 240
    h = 112

    top_cy = 400
    draw.polygon(
        [(cx, top_cy - h), (cx + w, top_cy), (cx, top_cy + h), (cx - w, top_cy)],
        outline=stroke,
        width=36,
    )
    for dy, col in ((128, muted_stroke), (244, muted_stroke)):
        cy = top_cy + dy
        draw.line([(cx - w, cy), (cx, cy + h), (cx + w, cy)], fill=col, width=34, joint="curve")

    base_256 = img.resize((256, 256), Image.Resampling.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base_256.save(
        str(out_path),
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    return out_path


def compile_native_winexe(icon_path: Path, exe_path: Path) -> Path:
    """使用 Windows 系统自带 .NET C# 编译器生成零黑框原生桌面可执行程序 (.exe)"""
    if not CSC_PATH.exists():
        raise RuntimeError(f"未找到系统内置编译器: {CSC_PATH}")

    escaped_root = str(PROJECT_ROOT).replace("\\", "\\\\")

    csharp_source = f"""
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("数理伴学私教 AI 工作台")]
[assembly: AssemblyProduct("数理伴学私教 AI 工作台")]
[assembly: AssemblyDescription("高中数理伴学私教 AI 复盘与共性教研工作台")]
[assembly: AssemblyVersion("1.0.0.0")]

namespace TutorWorkspaceLauncher
{{
    static class Program
    {{
        [STAThread]
        static void Main(string[] args)
        {{
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            string projectRoot = baseDir;

            if (!File.Exists(Path.Combine(projectRoot, ".venv", "Scripts", "python.exe")))
            {{
                projectRoot = "{escaped_root}";
            }}

            string pythonPath = Path.Combine(projectRoot, ".venv", "Scripts", "python.exe");
            string launcherScript = Path.Combine(projectRoot, "src", "web", "desktop_launcher.py");

            if (!File.Exists(pythonPath) || !File.Exists(launcherScript))
            {{
                MessageBox.Show(
                    "未找到工作台运行环境，请确认项目目录未被移动：\\n" + projectRoot,
                    "数理伴学私教 AI 工作台",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning
                );
                return;
            }}

            try
            {{
                string launchArgs = "--pin --tray";
                if (args != null && args.Length > 0 && args[0] == "--tray-silent")
                {{
                    launchArgs = "--tray --no-window";
                }}

                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = pythonPath;
                psi.Arguments = "\\"" + launcherScript + "\\" " + launchArgs;
                psi.WorkingDirectory = projectRoot;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                Process.Start(psi);
            }}
            catch (Exception ex)
            {{
                MessageBox.Show(
                    "启动工作台失败：" + ex.Message,
                    "数理伴学私教 AI 工作台",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
            }}
        }}
    }}
}}
"""

    with tempfile.TemporaryDirectory() as tmp_dir:
        cs_file = Path(tmp_dir) / "Launcher.cs"
        cs_file.write_text(csharp_source, encoding="utf-8-sig")

        cmd = [
            str(CSC_PATH),
            "/nologo",
            "/target:winexe",
            "/optimize+",
            f"/out:{exe_path}",
            f"/win32icon:{icon_path}",
            "/reference:System.Windows.Forms.dll",
            str(cs_file),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"编译 exe 失败:\n{res.stdout}\n{res.stderr}")

    return exe_path


def try_create_desktop_shortcut(exe_path: Path, icon_path: Path) -> tuple[bool, Path]:
    """在用户系统桌面创建【数理伴学私教 AI 工作台.lnk】快捷方式"""
    desktop_dir = Path(os.path.expanduser("~")) / "Desktop"
    lnk_path = desktop_dir / "数理伴学私教 AI 工作台.lnk"
    try:
        import win32com.client

        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortcut(str(lnk_path))
        shortcut.TargetPath = str(exe_path)
        shortcut.WorkingDirectory = str(PROJECT_ROOT)
        shortcut.IconLocation = f"{icon_path},0"
        shortcut.Description = "数理伴学私教 AI 工作台"
        shortcut.Save()
        return True, lnk_path
    except Exception:
        return False, lnk_path


def main() -> None:
    ico = generate_minimalist_icon(ICON_OUT)
    print(f"[1/3] 已生成低饱和度高清应用图标: {ico}")
    exe = compile_native_winexe(ico, EXE_OUT)
    print(f"[2/3] 已编译无黑框原生桌面软件: {exe} ({exe.stat().st_size // 1024} KB)")
    ok, lnk = try_create_desktop_shortcut(exe, ico)
    if ok:
        print(f"[3/3] 已在电脑桌面生成快捷图标: {lnk}")
    else:
        print(f"[3/3] 桌面快捷方式待在沙箱外写入或直接将 {exe.name} 发送到桌面快捷方式 ({lnk})")


if __name__ == "__main__":
    main()
