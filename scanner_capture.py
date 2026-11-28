"""Acquire one page via the Windows Image Acquisition common dialog."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image

from ocr_core import open_image


WIA_COMMAND = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
    $manager = New-Object -ComObject WIA.DeviceManager
    $scanners = @($manager.DeviceInfos | Where-Object { $_.Type -eq 1 })
    if ($scanners.Count -eq 0) { exit 3 }
    $dialog = New-Object -ComObject WIA.CommonDialog
    # Scanner, default intent, quality bias, driver format, device picker, common UI, no cancel error.
    $image = $dialog.ShowAcquireImage(1, 0, 131072, '{00000000-0000-0000-0000-000000000000}',
                                     $true, $true, $false)
    if ($null -eq $image) { exit 2 }
    $image.SaveFile($env:STUDYOCR_SCAN_FILE) | Out-Null
} catch {
    $errorRecord = $_
    for ($cause = $_.Exception; $null -ne $cause; $cause = $cause.InnerException) {
        $code = $cause.HResult.ToString('X8')
        if ($code -eq '800704C7') { exit 2 }
    }
    [Console]::Error.WriteLine($errorRecord.Exception.ToString())
    exit 1
}
"""


def run_wia(target):
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / (
        "WindowsPowerShell/v1.0/powershell.exe")
    try:
        return subprocess.run(
            [str(powershell), "-NoProfile", "-STA", "-NonInteractive", "-Command", WIA_COMMAND],
            env={**os.environ, "STUDYOCR_SCAN_FILE": str(target)}, capture_output=True,
            encoding="utf-8", errors="replace", timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("扫描等待超时，请关闭扫描窗口后重试") from error


def scan_page(max_pixels):
    if os.name != "nt":
        raise ValueError("扫描仪采集需要 Windows 的 WIA 驱动")
    with TemporaryDirectory(prefix="studyocr-wia-") as directory:
        target = Path(directory) / "scan.img"
        result = run_wia(target)
        if result.returncode == 2:
            return None
        if result.returncode == 3:
            raise ValueError("Windows 没有检测到 WIA 扫描仪。请确认设备已连接并安装 WIA 驱动")
        if result.returncode:
            detail = (result.stderr or result.stdout).splitlines()
            raise ValueError(f"Windows WIA 扫描失败。{detail[0][:500] if detail else ''}")
        if not target.is_file():
            raise ValueError("Windows 扫描对话框没有返回图像文件")
        with Image.open(target) as source:
            if getattr(source, "n_frames", 1) > 1:
                raise ValueError("扫描仪返回了多页图像。请选择单页扫描，或由设备软件保存成 PDF 后导入")
        return open_image(target, max_pixels=max_pixels)
