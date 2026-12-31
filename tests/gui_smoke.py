from __future__ import annotations

import argparse
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

URL_RE = re.compile(r"https?://127\.0\.0\.1:\d+/\?token=\S+")


def _start_url(process: subprocess.Popen, lines: queue.Queue, output: list[str]) -> str:
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            line = lines.get(timeout=0.25)
        except queue.Empty:
            if process.poll() is not None:
                break
            continue
        if "界面地址：" in line:
            return line.split("界面地址：", 1)[1].strip()
        hit = URL_RE.search(line)
        if hit:
            return hit.group(0)
    raise RuntimeError("GUI 未能启动：\n" + "".join(output))


def run(source: bool, exe: str) -> None:
    root = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-m", "azp"] if source else [str((root / exe).resolve())]
    command += ["gui", "--no-browser", "--port", "0"]
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    process = subprocess.Popen(
        command, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    lines: queue.Queue = queue.Queue()
    output: list[str] = []

    def read_output() -> None:
        for line in process.stdout:
            output.append(line)
            lines.put(line)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    try:
        url = _start_url(process, lines, output)
        parsed = urllib.parse.urlparse(url)
        token = urllib.parse.parse_qs(parsed.query)["token"][0]
        base = f"{parsed.scheme}://{parsed.netloc}"
        with urllib.request.urlopen(url, timeout=10) as response:
            html = response.read().decode("utf-8")
        if response.status != 200 or 'id="updateCheck"' not in html \
                or 'id="pickTargetDir"' not in html or 'id="pickLauncher"' not in html \
                or 'id="workers"' not in html or 'id="limitMbps"' not in html \
                or 'id="copyDiag"' not in html or 'id="langSelect"' not in html:
            raise AssertionError("主页或关键控件缺失")
        with urllib.request.urlopen(base + "/static/i18n.js", timeout=10) as response:
            i18n_script = response.read().decode("utf-8")
        if response.status != 200 or "AZP_I18N" not in i18n_script:
            raise AssertionError("多语言脚本缺失")
        with urllib.request.urlopen(base + "/static/app.js", timeout=10) as response:
            script = response.read().decode("utf-8")
        if response.status != 200 or "function showPlanError" not in script \
                or "function maintContext" not in script \
                or "function buildDiagnosticReport" not in script \
                or "function pickDir" not in script:
            raise AssertionError("前端脚本缺少关键功能")
        with urllib.request.urlopen(base + "/static/style.css", timeout=10) as response:
            if response.status != 200 or not response.read():
                raise AssertionError("样式文件为空")
        request = urllib.request.Request(
            base + "/api/update-status", data=b"{}",
            headers={"Content-Type": "application/json", "X-Azp-Token": token},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))
        if not data.get("ok") or "status" not in data:
            raise AssertionError("更新状态接口不可用")
        unauth_req = urllib.request.Request(
            base + "/api/pick-dir", data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(unauth_req, timeout=10)
            raise AssertionError("/api/pick-dir 缺少令牌鉴权")
        except urllib.error.HTTPError as exc:
            if exc.code != 403:
                raise AssertionError(f"/api/pick-dir 鉴权状态码异常：{exc.code}") from exc
        print("GUI smoke OK")
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        reader.join(timeout=1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", action="store_true")
    parser.add_argument("--exe", default="dist/azp.exe")
    args = parser.parse_args()
    run(args.source, args.exe)