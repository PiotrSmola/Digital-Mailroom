"""Draw docs/evaluation/results.svg from the committed evaluation reports (stdlib only).

    python chart.py <reports dir> <output.svg> <label>=<report file> ...

For each report: the full-pipeline row's "Correct documents withheld" and "Documents
needing attention withheld". Plotted: correct documents approved automatically
(1 - correct withheld) and documents needing attention withheld.
"""

import re
import sys
from pathlib import Path

FULL = "Extraction + rules + grounding (full pipeline)"


def ratio(cell: str) -> tuple[int, int]:
    match = re.match(r"\s*(\d+)/(\d+)", cell)
    if not match:
        raise ValueError(cell)
    return int(match[1]), int(match[2])


def full_row(text: str) -> tuple[tuple[int, int], tuple[int, int]]:
    for line in text.splitlines():
        if line.startswith(f"| {FULL} |"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            attention, unnecessary = ratio(cells[2]), ratio(cells[3])
            return (unnecessary[1] - unnecessary[0], unnecessary[1]), attention
    raise ValueError("no full pipeline row")


def main() -> None:
    base, out = Path(sys.argv[1]), Path(sys.argv[2])
    rows = []
    for arg in sys.argv[3:]:
        label, name = arg.split("=", 1)
        rows.append((label, *full_row((base / name).read_text(encoding="utf-8"))))
    left, bar_w, row_h, top = 250, 420, 58, 64
    width, height = left + bar_w + 130, top + row_h * len(rows) + 40
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Segoe UI, Helvetica, Arial, sans-serif" font-size="13">',
        "<style>",
        ".bg{fill:#ffffff}.t{fill:#1f2328}.m{fill:#59636e}.grid{stroke:#d1d9e0}"
        ".a{fill:#2f6fb3}.b{fill:#c27c0e}"
        "@media (prefers-color-scheme: dark){.bg{fill:#0d1117}.t{fill:#e6edf3}.m{fill:#9198a1}"
        ".grid{stroke:#3d444d}.a{fill:#6aa5e8}.b{fill:#e0a640}}",
        "</style>",
        f'<rect class="bg" width="{width}" height="{height}" rx="6"/>',
        f'<rect class="a" x="{left}" y="18" width="12" height="12" rx="2"/>'
        f'<text class="t" x="{left + 18}" y="29">correct documents approved automatically</text>',
        f'<rect class="b" x="{left}" y="38" width="12" height="12" rx="2"/>'
        f'<text class="t" x="{left + 18}" y="49">documents needing attention withheld</text>',
    ]
    for tick in (0, 25, 50, 75, 100):
        x = left + bar_w * tick / 100
        parts.append(f'<line class="grid" x1="{x}" y1="{top - 6}" x2="{x}" y2="{height - 30}"/>')
        parts.append(f'<text class="m" x="{x}" y="{height - 14}" text-anchor="middle">{tick} %</text>')
    for i, (label, (ok, ok_total), (att, att_total)) in enumerate(rows):
        y = top + i * row_h
        parts.append(f'<text class="t" x="{left - 12}" y="{y + 26}" text-anchor="end">{label}</text>')
        for j, (part, total, cls) in enumerate(((ok, ok_total, "a"), (att, att_total, "b"))):
            share = part / total if total else 0
            yy = y + 6 + j * 22
            parts.append(f'<rect class="{cls}" x="{left}" y="{yy}" width="{max(bar_w * share, 1):.1f}" height="18" rx="2"/>')
            parts.append(
                f'<text class="m" x="{left + bar_w * share + 6:.1f}" y="{yy + 14}">'
                f"{part}/{total} ({share:.0%})</text>"
            )
    parts.append("</svg>")
    out.write_text("\n".join(parts) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
