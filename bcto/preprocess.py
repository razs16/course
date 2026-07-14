#!/usr/bin/env python3
"""
Preprocess: Read local HTML pages and extract plain text.

Usage:
    python preprocess.py --input ./html --output ./output
    python preprocess.py --input ./html --output ./output --workers 8
"""

import argparse
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import trafilatura

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)


def list_html_files(input_dir: Path) -> list[Path]:
    return [p for p in input_dir.rglob("*") if p.suffix.lower() in {".html", ".htm"}]


def extract_text(html: str) -> str | None:
    return trafilatura.extract(
        html,
        include_comments=False,
        include_tables=True,
        no_fallback=False,
    )


def process_file(html_path: Path, input_dir: Path, output_dir: Path) -> tuple[Path, bool, str]:
    try:
        html = html_path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return html_path, False, f"read error: {e}"

    text = extract_text(html)
    if not text:
        return html_path, False, "no text extracted"

    rel_path = html_path.relative_to(input_dir)
    out_path = output_dir / rel_path.with_suffix(".txt")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    return html_path, True, str(out_path)


def main():
    parser = argparse.ArgumentParser(description="Extract text from local HTML pages")
    parser.add_argument("--input", required=True, help="Directory containing HTML files")
    parser.add_argument("--output", default="./output", help="Directory to write .txt files")
    parser.add_argument("--workers", type=int, default=4, help="Parallel processing workers")
    args = parser.parse_args()

    input_dir = Path(args.input)
    output_dir = Path(args.output)

    if not input_dir.exists():
        log.error("Input directory not found: %s", input_dir)
        return

    output_dir.mkdir(parents=True, exist_ok=True)

    files = list_html_files(input_dir)
    log.info("Found %d HTML files in %s", len(files), input_dir)

    if not files:
        log.warning("No HTML files found. Check your --input path.")
        return

    ok = fail = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(process_file, f, input_dir, output_dir): f for f in files}
        for future in as_completed(futures):
            path, success, detail = future.result()
            if success:
                ok += 1
                log.info("OK  %s -> %s", path.name, detail)
            else:
                fail += 1
                log.warning("FAIL %s: %s", path.name, detail)

    log.info("Done. %d extracted, %d failed.", ok, fail)


if __name__ == "__main__":
    main()
