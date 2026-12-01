"""Open the radio example using its own NeuroBoardGpt library and workspace."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


PROJECT = Path(__file__).resolve().parent
ROOT = PROJECT.parents[1]
sys.path.insert(0, str(ROOT))

from LibGpt.pcb_library.store import Library, LibraryError, json_text


def install_cards(library):
    packages = sorted((PROJECT / "library").glob("*.zip"))
    if not packages:
        raise LibraryError("Карточки приёмника отсутствуют.")

    with library.connect(write=True) as db:
        for package in packages:
            with ZipFile(package) as archive:
                card = json.loads(archive.read("component.json"))
            if card["schema_version"] != 1 or card["archived"] or card["assets"]:
                raise LibraryError(f"Формат карточки не поддерживается: {package.name}")
            design, footprint, profile = library.prepare(
                db, card["design"], card["profile"]["id"], card["profile"]["revision"]
            )
            identity = json_text([design["manufacturer"].casefold(), design["mpn"].casefold()])
            row = db.execute(
                "SELECT * FROM component WHERE id=? OR identity=?", (card["id"], identity)
            ).fetchone()
            if row is not None:
                installed = library.component_value(db, row)
                if (
                    installed["id"] != card["id"]
                    or installed["revision"] != card["revision"]
                    or installed["design"] != design
                    or installed["archived"]
                ):
                    raise LibraryError(f"В библиотеке примера изменена карточка {design['mpn']}.")
                continue
            db.execute(
                "INSERT INTO component (id, revision, identity, updated, design, footprint, profile) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    card["id"], card["revision"], identity, card["updated"],
                    json_text(design), json_text(footprint), json_text(profile),
                ),
            )
    return len(packages)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("view", nargs="?", choices=("schematic", "board", "library", "prepare"),
                        default="schematic")
    parser.add_argument("--state-dir", type=Path, default=ROOT / ".runtime" / "radio-receiver-demo")
    args = parser.parse_args()
    state = args.state_dir.resolve()
    library = Library(state / "library-data")
    count = install_cards(library)
    if args.view == "prepare":
        print(f"{count} cards  {library.root}")
        return 0

    command = [sys.executable, str(ROOT / "run-library.py")]
    if args.view == "library":
        return subprocess.call([*command, "--data-dir", str(library.root)], cwd=ROOT)

    options = [
        f"--{args.view}", "--data-dir", str(state / f"{args.view}-data"),
        "--library-dir", str(library.root),
    ]
    suffix = "pcbsch" if args.view == "schematic" else "pcbboard"
    payload = state / f"open-{args.view}.json"
    payload.write_text(
        json.dumps({"path": str(PROJECT / f"fm-radio.{suffix}")}), encoding="utf-8"
    )
    subprocess.run(
        [*command, *options, "--tool", f"open_{args.view}_file", "--args-file", str(payload)],
        cwd=ROOT,
        check=True,
    )
    return subprocess.call([*command, *options], cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
