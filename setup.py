#!/usr/bin/env python3
"""
Interactive cross-platform installer and updater for HyVis.
Uses Python standard library only (compatible with Python 3.11+).
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent

TORCH_BASE_SPEC = "torch>=2.7.1"
TORCH_LEGACY_CUDA_SPEC = "torch>=2.7.1,<=2.14.1"  # cu126 / cu130 stopped at 2.14.1
TORCH_EXTRA_DEPS = [
    "timm>=1.0.22",
    "transformers>=5.10.0",
    "safetensors>=0.6.2",
    "einops>=0.8.0",
]

ONNX_CPU_SPEC = "onnxruntime>=1.17.3"
ONNX_GPU_SPEC = "onnxruntime-gpu>=1.17.3"
ONNX_DML_SPEC = "onnxruntime-directml>=1.17.3"


# region ANSI Terminal Helpers


def _enable_windows_ansi() -> bool:
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        pass
    return False


_USE_COLOR = sys.stdout.isatty() and _enable_windows_ansi() and not os.environ.get("NO_COLOR")

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
CYAN = "\033[36m"


def _c(text: str, *codes: str) -> str:
    if not _USE_COLOR or not codes:
        return text
    return f"{''.join(codes)}{text}{RESET}"


def _banner(title: str) -> None:
    line = "=" * 64
    print(f"\n{_c(line, CYAN)}")
    print(f"  {_c(title, BOLD, CYAN)}")
    print(f"{_c(line, CYAN)}")


def _warn(msg: str) -> None:
    print(f"{_c('WARNING:', BOLD, YELLOW)} {_c(msg, YELLOW)}")


def _err(msg: str) -> None:
    print(f"{_c('ERROR:', BOLD, RED)} {_c(msg, RED)}", file=sys.stderr)


def _ok(msg: str) -> None:
    print(f"{_c('[OK]', BOLD, GREEN)} {msg}")


# endregion ANSI Terminal Helpers


# region Preflight & Installed Environment Inspection


def _run_preflight_checks() -> tuple[bool, bool, bool]:
    """
    Verify repository integrity and required tooling before showing interactive menus.
    Returns (ok, has_pip, has_uv).
    """
    if sys.version_info < (3, 11):  # noqa: UP036
        _err(
            f"Python 3.11+ is required (found {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}). "
            "Python 3.12 - 3.14 is recommended."
        )
        return False, False, False

    pyproject_path = ROOT_DIR / "pyproject.toml"
    if not pyproject_path.is_file():
        _err(f"Missing 'pyproject.toml' in {ROOT_DIR}. Run this setup script from the HyVis repository root.")
        return False, False, False

    required_files = (
        ROOT_DIR / "hyvis" / "__init__.py",
        ROOT_DIR / "hyvis" / "main.py",
        ROOT_DIR / "hyvis" / "gui" / "app.py",
    )
    missing = [str(p.relative_to(ROOT_DIR)) for p in required_files if not p.is_file()]
    if missing:
        nested = ROOT_DIR / "HyVis-main" / "hyvis" / "__init__.py"
        if nested.is_file():
            _err(
                f"HyVis package files appear to be nested inside '{ROOT_DIR / 'HyVis-main'}'. "
                "Move the contents up or run setup from inside 'HyVis-main'."
            )
        else:
            _err(
                f"Incomplete HyVis directory in {ROOT_DIR} (missing: {', '.join(missing)}). "
                "Make sure you downloaded/cloned the complete repository, not just the setup scripts."
            )
        return False, False, False

    needs_git = False
    try:
        pyproject_data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        deps = pyproject_data.get("project", {}).get("dependencies", [])
        needs_git = any("git+" in str(dep) for dep in deps)
    except Exception as exc:
        _warn(f"Could not parse pyproject.toml during preflight ({exc}); assuming git may be required.")
        needs_git = True

    if needs_git and shutil.which("git") is None:
        _err("'git' is required to install HyVis dependencies, but was not found on PATH.")
        if sys.platform == "win32":
            print("  Install Git for Windows: https://git-scm.com/downloads/win")
        else:
            print(
                "  Install git first (e.g., 'sudo apt install git', 'sudo pacman -S git', or 'sudo dnf install git')."
            )
        return False, False, False

    has_pip = importlib.util.find_spec("pip") is not None
    has_uv = shutil.which("uv") is not None
    if not has_pip and not has_uv:
        _err("Neither 'pip' (in .venv) nor 'uv' (on PATH) is available.")
        return False, False, False

    return True, has_pip, has_uv


def _installed_pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _is_hyvis_editable() -> bool:
    try:
        dist = importlib.metadata.distribution("hyvis")
        raw = dist.read_text("direct_url.json")
        if raw:
            data = json.loads(raw)
            return bool(data.get("dir_info", {}).get("editable", False))
    except Exception:
        pass
    return False


def _installed_onnx_summary() -> tuple[str, str] | None:
    for pkg in ("onnxruntime-gpu", "onnxruntime-directml", "onnxruntime"):
        ver = _installed_pkg_version(pkg)
        if ver is not None:
            return pkg, ver
    return None


def _installed_torch_tag() -> tuple[str, str] | None:
    """Return (full_version, local_tag) if torch is installed in current venv, else None."""
    ver = _installed_pkg_version("torch")
    if ver is None:
        return None
    local_tag = ver.split("+", 1)[1].lower() if "+" in ver else ""
    return ver, local_tag


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_pull_with_reload(
    *,
    dry_run: bool,
    action: str,
    editable: bool,
) -> None:
    """Pull latest commits if .git is present; re-exec setup.py if setup.py itself changed."""
    if not (ROOT_DIR / ".git").exists():
        _warn("No .git directory found (likely downloaded as a ZIP) — skipping git pull.")
        _warn("To enable automatic updates, clone with: git clone https://github.com/DraconicDragon/HyVis.git")
        return

    if shutil.which("git") is None:
        _warn("'git' not found on PATH — skipping git pull.")
        return

    print(f"\n{_c('[Update] Pulling latest changes from Git...', BOLD)}")
    self_path = Path(__file__).resolve()
    before_hash = _file_sha256(self_path) if self_path.is_file() else ""

    _run_cmd(["git", "pull"], dry_run=dry_run)

    if not dry_run and self_path.is_file():
        after_hash = _file_sha256(self_path)
        if before_hash and after_hash != before_hash:
            print(_c("  setup.py was updated; restarting with the new script...", CYAN))
            reexec_args = [sys.executable, str(self_path), "--skip-pull", "--action", action]
            if editable:
                reexec_args.append("--editable")
            os.execv(sys.executable, reexec_args)


# endregion Preflight & Installed Environment Inspection


# region Hardware Detection


@dataclass(frozen=True)
class NvidiaGPU:
    name: str
    compute_cap: tuple[int, int] | None
    driver_version: str


@dataclass(frozen=True)
class HardwareInfo:
    os_name: str
    arch: str
    nvidia_gpus: tuple[NvidiaGPU, ...]
    driver_cuda: tuple[int, int] | None
    amd_detected: bool
    intel_gpu_detected: bool
    apple_silicon: bool

    @property
    def min_compute_cap(self) -> tuple[int, int] | None:
        caps = [g.compute_cap for g in self.nvidia_gpus if g.compute_cap is not None]
        return min(caps) if caps else None


def _parse_ver_tuple(text: str) -> tuple[int, int] | None:
    m = re.search(r"(\d+)\.(\d+)", text.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)))


def _run_probe(cmd: list[str], timeout: float = 4.0) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
    except Exception:
        pass
    return None


def _probe_hardware() -> HardwareInfo:
    os_name = sys.platform
    arch = platform.machine().lower()
    nvidia_gpus: list[NvidiaGPU] = []
    driver_cuda: tuple[int, int] | None = None

    if shutil.which("nvidia-smi"):
        csv_out = _run_probe(["nvidia-smi", "--query-gpu=name,compute_cap,driver_version", "--format=csv,noheader"])
        if csv_out:
            for raw_line in csv_out.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 3:
                    name, cap_str, drv = parts[0], parts[1], parts[2]
                    nvidia_gpus.append(
                        NvidiaGPU(
                            name=name,
                            compute_cap=_parse_ver_tuple(cap_str),
                            driver_version=drv,
                        )
                    )

        smi_out = _run_probe(["nvidia-smi"])
        if smi_out:
            m = re.search(r"CUDA(?:\s+\w+)?\s+Version:\s*(\d+\.\d+)", smi_out)
            if m:
                driver_cuda = _parse_ver_tuple(m.group(1))

    amd_detected = False
    intel_gpu_detected = False

    if not nvidia_gpus:
        if os_name.startswith("linux"):
            if Path("/sys/class/kfd").exists() or shutil.which("rocm-smi"):
                amd_detected = True
            lspci_out = _run_probe(["lspci"]) if shutil.which("lspci") else None
            if lspci_out:
                for line in lspci_out.splitlines():
                    low = line.lower()
                    if any(k in low for k in ("vga", "3d", "display")):
                        if any(k in low for k in ("amd", "radeon", "advanced micro devices")):
                            amd_detected = True
                        if "intel" in low and any(k in low for k in ("arc", "dg2", "alchemist", "battlemage")):
                            intel_gpu_detected = True
        elif os_name == "win32":
            ps_out = _run_probe(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name",
                ]
            )
            if ps_out:
                low = ps_out.lower()
                if "amd" in low or "radeon" in low:
                    amd_detected = True
                if "intel" in low and "arc" in low:
                    intel_gpu_detected = True

    apple_silicon = os_name == "darwin" and arch in ("arm64", "aarch64")

    return HardwareInfo(
        os_name=os_name,
        arch=arch,
        nvidia_gpus=tuple(nvidia_gpus),
        driver_cuda=driver_cuda,
        amd_detected=amd_detected,
        intel_gpu_detected=intel_gpu_detected,
        apple_silicon=apple_silicon,
    )


# endregion Hardware Detection


# region Backend Catalog & Recommendation


@dataclass(frozen=True)
class TorchOption:
    key: str
    label: str
    backend_tag: str  # e.g. "cu132", "cu126", "cpu", "rocm", "xpu", "auto"
    torch_spec: str
    min_cap: tuple[int, int] | None = None
    min_driver_cuda: tuple[int, int] | None = None
    warning: str | None = None
    linux_only: bool = False


CUDA_WHEELS: tuple[TorchOption, ...] = (
    TorchOption(
        key="cu134",
        label="NVIDIA CUDA 13.4 (cu134)",
        backend_tag="cu134",
        torch_spec=TORCH_BASE_SPEC,
        min_cap=(7, 5),
        min_driver_cuda=(13, 4),
    ),
    TorchOption(
        key="cu132",
        label="NVIDIA CUDA 13.2 (cu132)",
        backend_tag="cu132",
        torch_spec=TORCH_BASE_SPEC,
        min_cap=(7, 5),
        min_driver_cuda=(13, 2),
    ),
    TorchOption(
        key="cu128",
        label="NVIDIA CUDA 12.8 (cu128)",
        backend_tag="cu128",
        torch_spec=TORCH_BASE_SPEC,
        min_cap=(7, 5),
        min_driver_cuda=(12, 8),
    ),
    TorchOption(
        key="cu126",
        label="NVIDIA CUDA 12.6 (cu126 - for GTX 9xx / 10xx / P40 / V100)",
        backend_tag="cu126",
        torch_spec=TORCH_LEGACY_CUDA_SPEC,
        min_cap=(5, 0),
        min_driver_cuda=(12, 6),
    ),
)


def _recommend_torch_key(hw: HardwareInfo) -> tuple[str, list[str]]:
    """Return (recommended_key, advisory_notes)."""
    notes: list[str] = []

    if hw.nvidia_gpus:
        cap = hw.min_compute_cap
        drv_cuda = hw.driver_cuda

        if cap is not None and cap < (5, 0):
            notes.append(
                f"Detected GPU compute capability {cap[0]}.{cap[1]} is older than Maxwell (sm_50). "
                "Modern PyTorch CUDA builds do not support it; CPU mode is recommended."
            )
            return "cpu", notes

        if cap is not None and cap < (7, 5):
            notes.append(
                f"Detected Maxwell/Pascal/Volta GPU (sm_{cap[0]}{cap[1]}). "
                "CUDA 13.x and newer cu128 builds dropped support for these cards; "
                "cu126 (torch<=2.14.1) is required."
            )
            if drv_cuda is not None and drv_cuda < (12, 6):
                notes.append(
                    f"Your NVIDIA driver reports max CUDA {drv_cuda[0]}.{drv_cuda[1]} (< 12.6). "
                    "Please update your NVIDIA driver before running CUDA inference."
                )
            return "cu126", notes

        if cap is not None and cap >= (10, 0) and drv_cuda is not None and drv_cuda < (12, 8):
            notes.append(
                f"Blackwell GPU (sm_{cap[0]}{cap[1]}) requires CUDA 12.8+ and an updated NVIDIA driver "
                f"(detected driver CUDA {drv_cuda[0]}.{drv_cuda[1]})."
            )

        if drv_cuda is not None:
            for opt in CUDA_WHEELS:
                if opt.min_driver_cuda and drv_cuda >= opt.min_driver_cuda:
                    return opt.key, notes
            notes.append(
                f"Your NVIDIA driver reports max CUDA {drv_cuda[0]}.{drv_cuda[1]}. "
                "Updating your NVIDIA driver is recommended for CUDA 12.8+ / 13.x."
            )
            return "cu126", notes

        notes.append("Could not determine driver CUDA version from nvidia-smi; defaulting recommendation to cu128.")
        return "cu128", notes

    if hw.amd_detected:
        if hw.os_name.startswith("linux"):
            notes.append(
                "AMD GPU detected. AMD ROCm is UNTESTED in HyVis (no hardware available to test), "
                "but may work on Linux with ROCm drivers installed."
            )
            return "rocm", notes
        notes.append(
            "AMD GPU detected on Windows. PyTorch ROCm wheels are Linux-only; "
            "CPU PyTorch is recommended (or experimental ONNX DirectML)."
        )
        return "cpu", notes

    if hw.intel_gpu_detected:
        notes.append("Intel Arc/GPU detected. Intel XPU is UNTESTED in HyVis, though it may work experimentally.")
        return "xpu", notes

    if hw.apple_silicon:
        notes.append(
            "Apple Silicon detected. MPS / macOS hardware is UNTESTED in HyVis; "
            "standard PyTorch includes MPS/CPU support."
        )
        return "cpu", notes

    notes.append("No dedicated NVIDIA GPU detected via nvidia-smi. Recommending CPU mode.")
    return "cpu", notes


# endregion Backend Catalog & Recommendation


# region Prompts


def _ask_yes_no(prompt: str, *, default: bool = True) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    while True:
        raw = input(f"{prompt} {suffix}: ").strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("Please enter 'y' or 'n'.")


def _ask_choice(prompt: str, valid_keys: set[str], *, default: str) -> str:
    while True:
        raw = input(f"{prompt} [default: {default}]: ").strip().lower()
        if not raw:
            return default
        if raw in valid_keys:
            return raw
        print(f"Invalid selection '{raw}'. Valid options: {', '.join(sorted(valid_keys, key=lambda s: (len(s), s)))}")


# endregion Prompts


# region Command Execution & Installation


def _run_cmd(cmd: list[str], *, dry_run: bool = False) -> None:
    display = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    print(f"  {_c('>', BOLD, CYAN)} {display}")
    if dry_run:
        return
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR), check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed with exit code {proc.returncode}: {display}")


def _install_hyvis_core(pkg_mgr: str, py_exe: str, *, editable: bool, dry_run: bool) -> None:
    print(f"\n{_c('[Step 1] Installing / updating HyVis & GUI dependencies...', BOLD)}")
    target = ["-e", "."] if editable else ["."]
    if pkg_mgr == "uv":
        _run_cmd(["uv", "pip", "install", "--python", py_exe, *target], dry_run=dry_run)
    else:
        _run_cmd([py_exe, "-m", "pip", "install", *target], dry_run=dry_run)


def _uninstall_torch(pkg_mgr: str, py_exe: str, *, dry_run: bool) -> None:
    if pkg_mgr == "uv":
        _run_cmd(["uv", "pip", "uninstall", "--python", py_exe, "torch"], dry_run=dry_run)
    else:
        _run_cmd([py_exe, "-m", "pip", "uninstall", "-y", "torch"], dry_run=dry_run)


def _install_torch_backend(pkg_mgr: str, py_exe: str, opt: TorchOption, *, dry_run: bool) -> None:
    print(f"\n{_c(f'[PyTorch] Installing {opt.label}...', BOLD)}")

    installed = _installed_torch_tag()
    if installed is not None and opt.backend_tag != "auto":
        full_ver, cur_tag = installed
        if cur_tag != opt.backend_tag:
            _warn(f"Existing torch {full_ver} differs from selected '{opt.backend_tag}'; replacing torch wheel.")
            _uninstall_torch(pkg_mgr, py_exe, dry_run=dry_run)

    if pkg_mgr == "uv":
        if opt.backend_tag == "auto":
            _run_cmd(
                ["uv", "pip", "install", "--python", py_exe, "--torch-backend=auto", opt.torch_spec, *TORCH_EXTRA_DEPS],
                dry_run=dry_run,
            )
            return

        # Use explicit --index-url + --no-upgrade-package torch so any uv version works for cu134+ / rocm / custom
        idx_url = f"https://download.pytorch.org/whl/{opt.backend_tag}"
        _run_cmd(["uv", "pip", "install", "--python", py_exe, "--index-url", idx_url, opt.torch_spec], dry_run=dry_run)
        _run_cmd(
            ["uv", "pip", "install", "--python", py_exe, "--no-upgrade-package", "torch", *TORCH_EXTRA_DEPS],
            dry_run=dry_run,
        )
        return

    # pip path: ALWAYS install torch from --index-url FIRST (no --extra-index-url so PyPI can't shadow!),
    # then install PyPI extra deps with --upgrade-strategy only-if-needed so torch wheel stays intact.
    index_url = f"https://download.pytorch.org/whl/{opt.backend_tag}"
    _run_cmd([py_exe, "-m", "pip", "install", opt.torch_spec, "--index-url", index_url], dry_run=dry_run)
    _run_cmd(
        [py_exe, "-m", "pip", "install", "--upgrade-strategy", "only-if-needed", *TORCH_EXTRA_DEPS],
        dry_run=dry_run,
    )


def _install_onnx_backend(pkg_mgr: str, py_exe: str, onnx_pkg: str, *, dry_run: bool) -> None:
    print(f"\n{_c(f'[ONNX] Installing {onnx_pkg}...', BOLD)}")
    if pkg_mgr == "uv":
        _run_cmd(["uv", "pip", "install", "--python", py_exe, onnx_pkg], dry_run=dry_run)
    else:
        _run_cmd([py_exe, "-m", "pip", "install", onnx_pkg], dry_run=dry_run)


def _verify_installation(py_exe: str, *, check_torch: bool, expect_cuda: bool, check_onnx: bool) -> None:
    print(f"\n{_c('[Verify] Checking installed environment...', BOLD)}")
    script_lines = [
        "import hyvis, vibe",
        "print('hyvis:', getattr(hyvis, '__version__', 'installed'))",
    ]
    if check_torch:
        script_lines.extend(
            [
                "import torch",
                "print('torch:', torch.__version__, '| cuda_available:', torch.cuda.is_available())",
                "if torch.cuda.is_available(): print('cuda_device:', torch.cuda.get_device_name(0))",
            ]
        )
    if check_onnx:
        script_lines.extend(
            [
                "import onnxruntime as ort",
                "print('onnxruntime:', ort.__version__, '| providers:', ort.get_available_providers())",
            ]
        )

    proc = subprocess.run([py_exe, "-c", "\n".join(script_lines)], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        _warn("Post-install verification raised an error:")
        print(proc.stderr or proc.stdout)
        return

    for line in proc.stdout.splitlines():
        print(f"  {line}")
        if expect_cuda and "cuda_available: False" in line:
            _warn(
                "PyTorch CUDA wheel was installed, but torch.cuda.is_available() returned False. "
                "Check your NVIDIA driver version, reboot if you just updated drivers, or verify GPU compatibility."
            )


# endregion Command Execution & Installation


# region Wizard Menus


def _build_torch_menu(hw: HardwareInfo, pkg_mgr: str) -> list[tuple[str, TorchOption]]:
    rec_key, _ = _recommend_torch_key(hw)
    items: list[tuple[str, TorchOption]] = []

    if pkg_mgr == "uv":
        items.append(
            (
                "0",
                TorchOption(
                    key="auto",
                    label="Auto-detect via uv (--torch-backend=auto)",
                    backend_tag="auto",
                    torch_spec=TORCH_BASE_SPEC,
                ),
            )
        )

    idx = 1
    for opt in CUDA_WHEELS:
        tag = f"  {_c('[Recommended]', BOLD, GREEN)}" if opt.key == rec_key else ""
        items.append((str(idx), dataclasses.replace(opt, label=f"{opt.label}{tag}")))
        idx += 1

    items.append(
        (
            str(idx),
            TorchOption(
                key="custom_cuda",
                label="Custom CUDA tag (e.g. cu136, cu130)",
                backend_tag="",
                torch_spec=TORCH_BASE_SPEC,
            ),
        )
    )
    idx += 1

    cpu_tag = f"  {_c('[Recommended]', BOLD, GREEN)}" if rec_key == "cpu" else ""
    items.append(
        (
            str(idx),
            TorchOption(
                key="cpu",
                label=f"CPU only{cpu_tag}",
                backend_tag="cpu",
                torch_spec=TORCH_BASE_SPEC,
            ),
        )
    )
    idx += 1

    if hw.os_name.startswith("linux"):
        rocm_tag = f"  {_c('[Recommended - UNTESTED]', BOLD, YELLOW)}" if rec_key == "rocm" else ""
        items.append(
            (
                str(idx),
                TorchOption(
                    key="rocm",
                    label=f"AMD ROCm (Linux only - {_c('UNTESTED', YELLOW)}){rocm_tag}",
                    backend_tag="rocm",
                    torch_spec=TORCH_BASE_SPEC,
                    linux_only=True,
                    warning=(
                        "AMD ROCm is UNTESTED in HyVis (author has no AMD GPU). "
                        "Code was written for CPU/NVIDIA CUDA; ROCm drivers are required and small tweaks may be needed."
                    ),
                ),
            )
        )
        idx += 1

    xpu_tag = f"  {_c('[Recommended - UNTESTED]', BOLD, YELLOW)}" if rec_key == "xpu" else ""
    items.append(
        (
            str(idx),
            TorchOption(
                key="xpu",
                label=f"Intel XPU / Arc ({_c('UNTESTED', YELLOW)}){xpu_tag}",
                backend_tag="xpu",
                torch_spec=TORCH_BASE_SPEC,
                warning=(
                    "Intel XPU is UNTESTED in HyVis (author has no Intel GPU). "
                    "Code was written for CPU/NVIDIA CUDA and may require manual adjustments."
                ),
            ),
        )
    )

    return items


def _prompt_torch_option(hw: HardwareInfo, pkg_mgr: str) -> TorchOption:
    items = _build_torch_menu(hw, pkg_mgr)
    rec_key, _ = _recommend_torch_key(hw)
    default_num = next((num for num, opt in items if opt.key == rec_key), "1")

    print(f"\n{_c('Select PyTorch build:', BOLD)}")
    print(
        _c(
            "  Note: PyTorch is recommended for broadest model compatibility (JTP-3/Hydra 3.5, ConvNeXt v2 Huge, etc.).",
            DIM,
        )
    )
    for num, opt in items:
        print(f"  [{num}] {opt.label}")

    by_num = dict(items)
    chosen_num = _ask_choice("PyTorch choice", set(by_num.keys()), default=default_num)
    chosen = by_num[chosen_num]

    if chosen.key == "custom_cuda":
        while True:
            tag = input("Enter PyTorch CUDA wheel tag (e.g. cu136, cu130, cu128): ").strip().lower()
            if re.fullmatch(r"cu\d{2,3}", tag):
                spec = TORCH_LEGACY_CUDA_SPEC if tag in ("cu126", "cu130") else TORCH_BASE_SPEC
                if tag in ("cu126", "cu130"):
                    _warn(f"{tag} wheels stopped at PyTorch 2.14.1; capping {spec}.")
                return TorchOption(key=tag, label=f"Custom CUDA ({tag})", backend_tag=tag, torch_spec=spec)
            print("Invalid tag format. Expected 'cu' followed by digits (example: cu136).")

    if chosen.key == "auto" and hw.min_compute_cap is not None and hw.min_compute_cap < (7, 5):
        print()
        _warn(
            "uv --torch-backend=auto may pick a cu128+ wheel based on driver version, which does not "
            "support GTX 9xx/10xx/V100 GPUs. Option [4] (cu126) is safer."
        )
        if not _ask_yes_no("Continue with uv auto-detect anyway?", default=False):
            return _prompt_torch_option(hw, pkg_mgr)

    if chosen.key == "rocm":
        print()
        _warn(chosen.warning or "")
        if not _ask_yes_no("Proceed with AMD ROCm (untested) anyway?", default=False):
            return _prompt_torch_option(hw, pkg_mgr)
        while True:
            tag = (
                input(
                    "Enter PyTorch ROCm wheel tag matching your system (e.g. rocm10.0, rocm7.14) [default: rocm10.0]: "
                )
                .strip()
                .lower()
            )
            tag = tag or "rocm10.0"
            if re.fullmatch(r"rocm\d+(?:\.\d+)?", tag):
                return dataclasses.replace(chosen, label=f"AMD ROCm ({tag})", backend_tag=tag)
            print("Invalid ROCm tag (example: rocm10.0 or rocm7.14).")

    if chosen.warning:
        print()
        _warn(chosen.warning)
        if not _ask_yes_no("Proceed with this untested/experimental backend anyway?", default=False):
            return _prompt_torch_option(hw, pkg_mgr)

    return chosen


def _prompt_onnx_option(hw: HardwareInfo) -> str:
    print(f"\n{_c('Select ONNX Runtime build:', BOLD)}")
    print(
        _c(
            "  Note: Some models (like JTP-3 and Hydra 3.5) do not have ONNX weights.",
            DIM,
        )
    )
    options: list[tuple[str, str, str, str | None]] = [
        (
            "1",
            ONNX_GPU_SPEC,
            f"NVIDIA CUDA GPU (onnxruntime-gpu) - {_c('may require system CUDA & cuDNN', YELLOW)}",
            (
                "onnxruntime-gpu may require compatible CUDA (Toolkit) and cuDNN libraries installed on your system "
                "(especially on Linux via your distro package manager)."
            ),
        ),
        ("2", ONNX_CPU_SPEC, "CPU only (onnxruntime)", None),
    ]
    if hw.os_name == "win32":
        options.append(
            (
                "3",
                ONNX_DML_SPEC,
                f"Windows DirectML (AMD/Intel - {_c('UNTESTED; probably slow', YELLOW)})",
                "DirectML is UNTESTED in HyVis.",
            )
        )

    default_num = "1" if hw.nvidia_gpus else "2"
    for num, _, label, _ in options:
        rec = f"  {_c('[Recommended]', BOLD, GREEN)}" if num == default_num else ""
        print(f"  [{num}] {label}{rec}")

    by_num = {num: (pkg, warn) for num, pkg, _, warn in options}
    chosen_num = _ask_choice("ONNX choice", set(by_num.keys()), default=default_num)
    pkg, warn_msg = by_num[chosen_num]
    if warn_msg:
        print()
        _warn(warn_msg)
        if pkg == ONNX_DML_SPEC and not _ask_yes_no("Proceed with DirectML (untested) anyway?", default=False):
            return _prompt_onnx_option(hw)
    return pkg


# endregion Wizard Menus


def _read_hyvis_version() -> str:
    pyproject = ROOT_DIR / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            return str(data.get("project", {}).get("version", "unknown"))
        except Exception:
            pass
    return "unknown"


def _print_completion_footer(*, is_update: bool) -> None:
    _banner("Update Complete!" if is_update else "Installation Complete!")
    if sys.platform == "win32":
        print("  Activate venv : .venv\\Scripts\\activate.bat")
        re_run = "setup_windows.bat"
    else:
        print("  Activate venv : source .venv/bin/activate")
        re_run = "./setup_linux.sh"
    print("  Launch GUI    : hyvis-gui")
    print("  Launch CLI    : hyvis path/to/config.toml")
    print(_c(f"\n  Tip: Re-run {re_run} (or setup.py) anytime to update HyVis or change backends.", DIM))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Interactive installer and updater for HyVis.")
    parser.add_argument("--editable", "-e", action="store_true", help="Install HyVis in editable mode (-e .)")
    parser.add_argument("--dry-run", action="store_true", help="Detect hardware and print commands without installing.")
    parser.add_argument("--update", action="store_true", help="Run Quick Update directly without showing the menu.")
    parser.add_argument("--skip-pull", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--action", choices=("quick", "reconfigure"), default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    repo_version = _read_hyvis_version()
    _banner(f"HyVis Setup & Updater (repo v{repo_version})")

    if args.dry_run:
        _warn("DRY-RUN mode enabled: no packages will be downloaded or modified.")

    py_ver = sys.version_info
    print(f"  Python  : {py_ver.major}.{py_ver.minor}.{py_ver.micro} ({sys.executable})")
    print(f"  OS/Arch : {sys.platform} / {platform.machine()}")
    print(f"  Project : {ROOT_DIR}")

    ok, has_pip, has_uv = _run_preflight_checks()
    if not ok:
        return 1

    if py_ver < (3, 12):
        print()
        _warn(
            "Python 3.11 is currently supported, but Python 3.12–3.14 is strongly recommended "
            "(PyAV v19+ requires 3.12+ and 3.11 support may be dropped soon)."
        )
    elif py_ver >= (3, 15):
        print()
        _warn(
            f"Python {py_ver.major}.{py_ver.minor} detected. Some dependencies (like pillow-jxl-plugin) "
            "may not have prebuilt wheels yet; Python 3.12–3.14 is recommended."
        )

    installed_hyvis = _installed_pkg_version("hyvis")
    installed_torch = _installed_torch_tag()
    installed_onnx = _installed_onnx_summary()
    was_editable = _is_hyvis_editable() if installed_hyvis is not None else False
    effective_editable = args.editable or was_editable

    # 1. Existing installation menu (unless --update or post-reload --action was passed)
    action = args.action
    if action is None and args.update:
        action = "quick"

    if installed_hyvis is not None and action is None:
        print(f"\n{_c(f'Detected existing HyVis installation (v{installed_hyvis}):', BOLD)}")
        print(f"  - Install mode : {'editable (-e .)' if was_editable else 'standard'}")
        print(f"  - PyTorch      : {installed_torch[0] if installed_torch else 'not installed'}")
        print(f"  - ONNX Runtime : {f'{installed_onnx[0]} {installed_onnx[1]}' if installed_onnx else 'not installed'}")

        print(f"\n{_c('Choose an action:', BOLD)}")
        print(f"  [1] Quick Update {_c('(git pull + update HyVis, keep current backends)', GREEN)}")
        print("  [2] Reconfigure / Change Backends (git pull + backend setup wizard)")
        print("  [3] Exit")

        choice = _ask_choice("Action", {"1", "2", "3"}, default="1")
        if choice == "3":
            print("No changes made.")
            return 0
        action = "quick" if choice == "1" else "reconfigure"

    py_exe = sys.executable

    # 2. Quick Update path
    if action == "quick":
        try:
            if not args.skip_pull:
                _git_pull_with_reload(dry_run=args.dry_run, action="quick", editable=effective_editable)

            pkg_mgr = "uv" if has_uv else "pip"
            _install_hyvis_core(pkg_mgr, py_exe, editable=effective_editable, dry_run=args.dry_run)
        except KeyboardInterrupt:
            print()
            _warn("Update interrupted by user.")
            return 130
        except Exception as exc:
            print()
            _err(str(exc))
            return 1

        if not args.dry_run:
            expect_cuda = installed_torch is not None and installed_torch[1].startswith("cu")
            _verify_installation(
                py_exe,
                check_torch=(installed_torch is not None),
                expect_cuda=expect_cuda,
                check_onnx=(installed_onnx is not None),
            )

        _print_completion_footer(is_update=True)
        return 0

    # 3. Full Install or Reconfigure Backends path
    if action == "reconfigure" and not args.skip_pull:
        try:
            _git_pull_with_reload(dry_run=args.dry_run, action="reconfigure", editable=effective_editable)
        except KeyboardInterrupt:
            print()
            _warn("Update interrupted by user.")
            return 130
        except Exception as exc:
            print()
            _err(str(exc))
            return 1

    # Package manager selection (pip default; offer uv if present)
    if not has_pip and has_uv:
        _warn("pip is not installed in this .venv; using uv automatically.")
        pkg_mgr = "uv"
    elif has_uv:
        print(f"\n{_c('Package Manager:', BOLD)}")
        print("  [1] pip (Default)")
        print("  [2] uv  (Detected on PATH - faster installs, supports --torch-backend=auto)")
        pkg_mgr = "uv" if _ask_choice("Choose package manager", {"1", "2"}, default="1") == "2" else "pip"
    else:
        pkg_mgr = "pip"
        print(f"\n  Package manager: {_c('pip', BOLD)} (uv not found on PATH)")

    # Hardware detection
    print(f"\n{_c('Probing GPU & drivers...', DIM)}")
    hw = _probe_hardware()
    if hw.nvidia_gpus:
        for i, gpu in enumerate(hw.nvidia_gpus):
            cap_txt = f"sm_{gpu.compute_cap[0]}{gpu.compute_cap[1]}" if gpu.compute_cap else "unknown arch"
            print(f"  GPU #{i}: {_c(gpu.name, BOLD)} ({cap_txt}, driver {gpu.driver_version})")
        if hw.driver_cuda:
            print(f"  Driver max CUDA: {_c(f'{hw.driver_cuda[0]}.{hw.driver_cuda[1]}', BOLD)}")
    elif hw.amd_detected:
        print(f"  GPU: {_c('AMD GPU detected', YELLOW)} (UNTESTED)")
    elif hw.intel_gpu_detected:
        print(f"  GPU: {_c('Intel Arc/GPU detected', YELLOW)} (UNTESTED)")
    elif hw.apple_silicon:
        print(f"  GPU: {_c('Apple Silicon detected', YELLOW)} (UNTESTED)")
    else:
        print("  GPU: None detected (CPU)")

    _, notes = _recommend_torch_key(hw)
    if notes:
        print()
        for note in notes:
            print(f"  {_c('Note:', BOLD, CYAN)} {note}")

    # High-level backend choice
    print(f"\n{_c('Choose inference backend to install:', BOLD)}")
    print(f"  [1] PyTorch      {_c('(Recommended - highest model compatibility)', GREEN)}")
    print("  [2] ONNX Runtime")
    print("  [3] Both PyTorch + ONNX Runtime (Not usually needed, but if you want to, go ahead)")
    print(
        "  [4] Skip backend installation. You won't be able to run HyVis but you will be able to use the GUI to create/edit config files."
    )
    mode = _ask_choice("Backend choice", {"1", "2", "3", "4"}, default="1")

    torch_opt: TorchOption | None = None
    onnx_pkg: str | None = None
    if mode in ("1", "3"):
        torch_opt = _prompt_torch_option(hw, pkg_mgr)
    if mode in ("2", "3"):
        onnx_pkg = _prompt_onnx_option(hw)

    # Summary & confirmation
    print(f"\n{_c('Setup Summary:', BOLD)}")
    print(f"  - Package manager : {pkg_mgr}")
    print(f"  - HyVis core/GUI  : {'editable (-e .)' if effective_editable else 'standard (.)'}")
    print(f"  - PyTorch         : {torch_opt.label if torch_opt else 'skipped'}")
    print(f"  - ONNX Runtime    : {onnx_pkg or 'skipped'}")

    if not _ask_yes_no("\nProceed?", default=True):
        print("Cancelled.")
        return 0

    try:
        _install_hyvis_core(pkg_mgr, py_exe, editable=effective_editable, dry_run=args.dry_run)
        if torch_opt is not None:
            _install_torch_backend(pkg_mgr, py_exe, torch_opt, dry_run=args.dry_run)
        if onnx_pkg is not None:
            _install_onnx_backend(pkg_mgr, py_exe, onnx_pkg, dry_run=args.dry_run)
    except KeyboardInterrupt:
        print()
        _warn("Setup interrupted by user. Cached wheels are preserved; re-run this script to resume safely.")
        return 130
    except Exception as exc:
        print()
        _err(str(exc))
        _warn("Your virtual environment and download cache are intact. Fix the error above and re-run to resume.")
        return 1

    if not args.dry_run:
        expect_cuda = torch_opt is not None and torch_opt.backend_tag.startswith("cu")
        _verify_installation(
            py_exe,
            check_torch=(torch_opt is not None),
            expect_cuda=expect_cuda,
            check_onnx=(onnx_pkg is not None),
        )

    _print_completion_footer(is_update=(installed_hyvis is not None))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print()
        _warn("Cancelled by user.")
        raise SystemExit(130)
