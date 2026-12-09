"""Load markdown documents and split them into sections with team/date/version metadata."""
import re
from pathlib import Path

import yaml


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _version_key(v) -> tuple:
    return tuple(int(p) for p in re.findall(r"\d+", str(v)))


def load_documents(doc_dir: str | Path) -> list[dict]:
    """Parse front matter; keep only the latest version of each doc_id."""
    latest: dict[str, dict] = {}
    for path in sorted(Path(doc_dir).glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        m = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, re.S)
        if not m:
            continue
        meta = yaml.safe_load(m.group(1))
        doc = {
            "doc_id": meta["doc_id"],
            "title": meta["title"],
            "team": meta["team"],
            "date": str(meta.get("date", "")),
            "version": str(meta.get("version", "")),
            "body": m.group(2),
        }
        prev = latest.get(doc["doc_id"])
        if prev is None or _version_key(doc["version"]) > _version_key(prev["version"]):
            latest[doc["doc_id"]] = doc
    return list(latest.values())


def split_sections(doc: dict, granularity: str = "subsection") -> list[dict]:
    """Split by `##`; when a chapter has `###` subsections and granularity is
    'subsection', each subsection becomes its own chunk (with the chapter as context)."""
    chunks, chapter, heading, buf = [], None, None, []

    def flush():
        text = "\n".join(buf).strip()
        if heading and text:
            path = f"{chapter} > {heading}" if chapter and chapter != heading else heading
            chunks.append({
                **{k: doc[k] for k in ("doc_id", "title", "team", "date", "version")},
                "section_id": slug(heading),
                "section": path,
                "text": text,
            })

    for line in doc["body"].splitlines():
        if line.startswith("## "):
            flush()
            chapter = heading = line[3:].strip()
            buf = []
        elif line.startswith("### ") and granularity == "subsection":
            flush()
            heading = line[4:].strip()
            buf = []
        elif heading:
            buf.append(line)
    flush()
    return chunks


def build_chunks(doc_dir, granularity="subsection"):
    docs = load_documents(doc_dir)
    return docs, [c for d in docs for c in split_sections(d, granularity)]
