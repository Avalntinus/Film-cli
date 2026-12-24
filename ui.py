"""Selector interaktif TUI memakai fzf dengan fallback menu angka bawaan."""

from __future__ import annotations

import shutil
import subprocess
import sys
from typing import Callable, Sequence, TypeVar

T = TypeVar("T")


def _select_with_fzf(
    labels: Sequence[str],
    *,
    prompt: str,
    fzf_path: str,
    header: str | None = None,
) -> int | None:
    lines = [f"{idx}\t{label}" for idx, label in enumerate(labels)]
    cmd = [
        fzf_path,
        "--delimiter=\t",
        "--with-nth=2..",
        "--height=65%",
        "--layout=reverse",
        "--border",
        "--ansi",
        f"--prompt={prompt} ",
    ]
    if header:
        cmd.append(f"--header={header}")

    proc = subprocess.run(
        cmd,
        input="\n".join(lines),
        text=True,
        stdout=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None

    selected_line = proc.stdout.strip().splitlines()[0]
    try:
        return int(selected_line.split("\t", 1)[0])
    except (ValueError, IndexError):
        return None


def _select_with_numbers(
    labels: Sequence[str],
    *,
    prompt: str,
    header: str | None = None,
) -> int | None:
    if header:
        print(f"\n=== {header} ===")
    for idx, label in enumerate(labels, start=1):
        print(f"  {idx:2d}. {label}")
    print("   0. Batal / Keluar")

    while True:
        try:
            choice = input(f"\n{prompt} [1-{len(labels)}, 0=batal]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return None

        if choice in ("0", "q", "quit", ""):
            return None
        if choice.isdigit():
            num = int(choice)
            if 1 <= num <= len(labels):
                return num - 1
        print(f"Pilihan tidak valid. Masukkan angka 1-{len(labels)} atau 0 untuk batal.")


def select_item(
    items: Sequence[T],
    *,
    label_fn: Callable[[T], str],
    prompt: str = "Pilih >",
    header: str | None = None,
    fzf_path: str = "fzf",
    use_fzf: bool = True,
) -> T | None:
    """Menampilkan menu pilihan (fzf jika tersedia, fallback ke menu angka)."""
    if not items:
        return None

    labels = [label_fn(item) for item in items]
    can_use_fzf = use_fzf and bool(shutil.which(fzf_path)) and sys.stdin.isatty()

    if can_use_fzf:
        chosen_idx = _select_with_fzf(
            labels, prompt=prompt, fzf_path=fzf_path, header=header
        )
    else:
        chosen_idx = _select_with_numbers(labels, prompt=prompt, header=header)

    if chosen_idx is None:
        return None
    return items[chosen_idx]
