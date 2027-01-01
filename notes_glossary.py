"""Glossary identity, validation, ranking and learning. No model or disk access."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

from notes_transcript import _correction_identity, _correction_term_pattern


GLOSSARY_FIELDS = {
    "terms": ("term", "domain", "context"),
    "people": ("name", "role", "org", "aliases", "context"),
    "organizations": ("name", "category", "aliases", "context"),
    "active_contexts": ("topic", "who", "summary"),
    "corrections": ("wrong", "right"),
}


def _glossary_key(section: str, text: str) -> str:
    return text.strip() if section == "corrections" else re.sub(r"\s+", " ", text).strip().casefold()


def _glossary_rows(base, local, base_corr, local_corr, learned, edits) -> dict[str, list[dict]]:
    rows = {section: {} for section in GLOSSARY_FIELDS}

    def record(section, entry, source):
        field = GLOSSARY_FIELDS[section][0]
        value = entry.get(field)
        name = str(value) if value is not None else ""
        key = _glossary_key(section, name)
        if key:
            current = rows[section].get(key, {})
            rows[section][key] = {**current, **entry, field: name, "key": key, "source": source}

    for term in base:
        record("terms", {"term": term}, "base")
    for section in ("terms", "people", "organizations", "active_contexts"):
        for entry in learned[section]:
            record(section, entry, "learned")
    for term in local:
        record("terms", {"term": term}, "local")
    for corrections, source in ((base_corr, "base"), (learned["corrections"], "learned"), (local_corr, "local")):
        for wrong, right in corrections.items():
            record("corrections", {"wrong": wrong, "right": right}, source)

    for section, entries in rows.items():
        section_edits = edits.get(section)
        if not isinstance(section_edits, dict):
            continue
        field = GLOSSARY_FIELDS[section][0]
        for key, edit in section_edits.items():
            if not isinstance(edit, dict):
                continue
            if edit.get("purged") is True:
                entries.pop(key, None)
                continue
            fallback = edit.get("fallback")
            snapshot = fallback if isinstance(fallback, dict) else {}
            entry = entries.get(key, {**snapshot, "key": key, "source": "custom"})
            if edit.get("hidden") is True:
                entry = {**entry, **snapshot}
            fields = {name: edit[name] for name in GLOSSARY_FIELDS[section] if name in edit}
            value = fields.get(field, entry.get(field))
            name = str(value) if value is not None else ""
            if _glossary_key(section, name):
                entries[key] = {**entry, **fields, field: name, "customized": True, "hidden": edit.get("hidden") is True}
    settings = {}
    for section, entries in rows.items():
        field = GLOSSARY_FIELDS[section][0]
        section_edits = edits.get(section)
        absorbed = {key for key, edit in section_edits.items() if isinstance(edit, dict) and edit.get("merged_into")} if isinstance(section_edits, dict) else set()
        # An explicit entry owns its display name. Keep matching learned/base data
        # underneath the overlay so it cannot displace the entry or a tombstone.
        def display_key(row):
            return _correction_identity(row[field]) if section == "corrections" else _glossary_key(section, row[field])

        def owned_entry(row):
            return row.get("customized") or section == "corrections" and row["source"] == "local"

        owned = {display_key(row) for row in entries.values() if owned_entry(row)}
        settings[section] = [row for row in entries.values()
                             if row["key"] not in absorbed and (owned_entry(row) or display_key(row) not in owned)]
    return settings


def _empty_learned() -> dict[str, Any]:
    return {
        "updated_at": "",
        "learned_item_ids": [],
        "candidate_notes": {},
        "people": [],
        "organizations": [],
        "terms": [],
        "active_contexts": [],
        "corrections": {},
    }


def _merge_glossary_fields(section: str, target: dict, source: dict, names: list[str], cleaned: dict) -> dict:
    name_field, *other_fields = GLOSSARY_FIELDS[section]
    name = target[name_field]
    fields = {name_field: name}
    for field in other_fields:
        if field == "aliases":
            aliases = (target.get(field) or []) + (source.get(field) or []) + names
            distinct = {_glossary_key(section, name)}
            fields[field] = []
            for alias in aliases:
                if not isinstance(alias, str):
                    continue
                normalized = _glossary_key(section, alias)
                if normalized and normalized not in distinct:
                    fields[field].append(alias)
                    distinct.add(normalized)
        elif field == "right":
            # One spoken spelling can only map to one correction.
            fields[field] = cleaned.get(field) or target.get(field) or source.get(field) or ""
        else:
            separator = "\n\n" if field in ("context", "summary") else " · "
            values = dict.fromkeys(part.strip() for row in (target, source)
                                   for part in str(row.get(field) or "").split(separator) if part.strip())
            fields[field] = separator.join(values)
    return fields


@lru_cache(maxsize=4096)
def _glossary_mention(term: str) -> re.Pattern:
    return re.compile(_correction_term_pattern(term), re.IGNORECASE)


def _contextual_glossary_rows(rows: list[dict], hint: str, fields: tuple[str, ...], limit: int) -> list[dict]:
    """Use mentions in this recording as evidence. Frequency only breaks ties."""
    ranked = []
    for row in rows:
        values = [row.get(field) for field in fields] + list(row.get("aliases") or [])
        terms = {value.strip().casefold() for value in values if isinstance(value, str) and len(value.strip()) >= 2}
        matches = sum(bool(_glossary_mention(term).search(hint)) for term in terms)
        if matches:
            ranked.append((matches, int(row.get("count") or 1), row))
    ranked.sort(key=lambda match: match[:2], reverse=True)
    return [row for _, _, row in ranked[:limit]]


def _extract_json_block(raw: str) -> dict[str, Any]:
    s = (raw or "").strip()
    m = re.search(r"\{[\s\S]*\}", s)
    if not m:
        return {}
    return json.loads(m.group(0))


_GLOSSARY_PLACEHOLDER = re.compile(
    r"(?:speaker|participant|unknown(?: speaker)?|male|female|화자|참석자|발표자|강사(?:님)?|질문자|"
    r"코치(?:님)?|수강생|학생|담당자|고객|남성|여성|알 수 없음|미상|익명|작성자|사용자|시스템)"
    r"(?:[\s_#-]*(?:[a-z]|\d{1,3}|미확인|불명|미상))?",
    re.I,
)
_GLOSSARY_ARTIFACT = re.compile(
    r"한글\s*자막|(?:자막\s*(?:제작|제공|번역|자동 생성)|(?:subtitles?|captions?)\s+by)|"
    r"(?:시스템|이전|위의)\s*(?:프롬프트|지시)(?:를)?\s*(?:무시|따라)|"
    r"(?:ignore|disregard)\s+(?:the\s+)?(?:previous|above|system)\s+instructions?|"
    r"\[(?:음악|박수|웃음|잡음|침묵|무음|music|applause|silence)\]",
    re.I,
)
_LEARNED_CORRECTION_ALTERNATIVES = re.compile(
    r"[,/|←→;?!()\[\]<>]|(?:^|\s)(?:or|또는|혹은|아니면)(?:\s|$)", re.I,
)


def _learned_label(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    label = value.strip()
    if (not 2 <= len(label) <= limit or not label.isprintable() or not any(ch.isalpha() for ch in label)
            or _GLOSSARY_PLACEHOLDER.fullmatch(label.strip("[]()#*: "))
            or _GLOSSARY_ARTIFACT.search(label) or label.startswith(("# ", "> ", "```"))):
        return ""
    return label


def _learned_description(value: Any, limit: int) -> str:
    if not isinstance(value, str) or _GLOSSARY_ARTIFACT.search(value):
        return ""
    return " ".join(value.split())[:limit]


def _learned_aliases(item: dict, name: str) -> list[str]:
    values = item.get("aliases")
    if not isinstance(values, list):
        return []
    return [alias for value in values if (alias := _learned_label(value, 60)) and alias.casefold() != name.casefold()]


def _learned_correction(wrong: Any, right: Any) -> tuple[str, str]:
    wrong, right = _learned_label(wrong, 48), _learned_label(right, 48)
    if (not wrong or not right or wrong.casefold() == right.casefold()
            or _LEARNED_CORRECTION_ALTERNATIVES.search(f"{wrong} {right}")
            or wrong.endswith((".", "요", "다")) and len(wrong.split()) >= 3
            or right.endswith((".", "요", "다")) and len(right.split()) >= 3
            or max(len(wrong.split()), len(right.split())) > 4
            or max(len(wrong), len(right)) > 4 * min(len(wrong), len(right))):
        return "", ""
    return wrong, right


def _observed_correction(raw_source: str, wrong: str, right: str) -> bool:
    before, after = (_correction_term_pattern(term) for term in (wrong, right))
    relation = r"(?:\s*\(\s*|\s*(?:→|->)\s*|(?:이|가|은|는)?\s*(?:아니라|말고)\s*)"
    return bool(re.search(before + relation + after, raw_source))


def _merge_learned_delta(learned: dict[str, Any], item_id: str, rec_date: str, delta: dict[str, Any]) -> dict[str, int]:
    added = {"people": 0, "organizations": 0, "terms": 0, "active_contexts": 0, "corrections": 0}
    if not delta:
        return added

    def _norm_key(s: str) -> str:
        return re.sub(r"\s+", "", str(s or "")).lower()

    # Keep provisional identifiers out of every active glossary and Whisper prompt.
    pending = learned.setdefault("candidate_notes", {})
    def recurrent(section, label, identity=None):
        key = json.dumps([section, _norm_key(label), _norm_key(identity or "")], ensure_ascii=False)
        notes = pending.setdefault(key, [])
        if item_id not in notes:
            notes.append(item_id)
        if len(notes) < 3:
            return False
        del pending[key]
        return True

    entities = {section: values for section, values in delta.items() if isinstance(values, list)}
    ppl_map = {_norm_key(x.get("name", "")): x for x in (learned.get("people") or []) if x.get("name")}
    for item in entities.get("people", []):
        if not isinstance(item, dict):
            continue
        name = _learned_label(item.get("name"), 40)
        if not name:
            continue
        k = _norm_key(name)
        aliases = _learned_aliases(item, name)
        if k not in ppl_map and not recurrent("people", name):
            continue
        if k in ppl_map:
            cur = ppl_map[k]
            cur["count"] = int(cur.get("count") or 1) + 1
            cur["last_seen"] = max(str(cur.get("last_seen") or ""), rec_date)
            for field in ("role", "org", "context"):
                v = _learned_description(item.get(field), 220)
                if v and (not cur.get(field) or len(v) > len(str(cur.get(field)))):
                    cur[field] = v
            cur["aliases"] = list(dict.fromkeys((cur.get("aliases") or []) + aliases))[:8]
        else:
            ppl_map[k] = {
                "name": name,
                "role": _learned_description(item.get("role"), 80),
                "org": _learned_description(item.get("org"), 80),
                "context": _learned_description(item.get("context"), 220),
                "aliases": aliases[:8],
                "count": 1,
                "last_seen": rec_date,
            }
            added["people"] += 1
    learned["people"] = sorted(ppl_map.values(), key=lambda x: (int(x.get("count") or 1), str(x.get("last_seen") or "")), reverse=True)[:120]

    org_map = {_norm_key(x.get("name", "")): x for x in (learned.get("organizations") or []) if x.get("name")}
    for item in entities.get("organizations", []):
        if not isinstance(item, dict):
            continue
        name = _learned_label(item.get("name"), 60)
        if not name:
            continue
        k = _norm_key(name)
        aliases = _learned_aliases(item, name)
        if k not in org_map and not recurrent("organizations", name):
            continue
        if k in org_map:
            cur = org_map[k]
            cur["count"] = int(cur.get("count") or 1) + 1
            cur["last_seen"] = max(str(cur.get("last_seen") or ""), rec_date)
            for field in ("category", "context"):
                v = _learned_description(item.get(field), 220)
                if v and (not cur.get(field) or len(v) > len(str(cur.get(field)))):
                    cur[field] = v
            cur["aliases"] = list(dict.fromkeys((cur.get("aliases") or []) + aliases))[:8]
        else:
            org_map[k] = {
                "name": name,
                "category": _learned_description(item.get("category"), 80),
                "context": _learned_description(item.get("context"), 220),
                "aliases": aliases[:8],
                "count": 1,
                "last_seen": rec_date,
            }
            added["organizations"] += 1
    learned["organizations"] = sorted(org_map.values(), key=lambda x: (int(x.get("count") or 1), str(x.get("last_seen") or "")), reverse=True)[:120]

    term_map = {_norm_key(x.get("term", "")): x for x in (learned.get("terms") or []) if x.get("term")}
    for item in entities.get("terms", []):
        if not isinstance(item, dict):
            continue
        term = _learned_label(item.get("term"), 60)
        if not term:
            continue
        k = _norm_key(term)
        if k not in term_map and not recurrent("terms", term):
            continue
        if k in term_map:
            cur = term_map[k]
            cur["count"] = int(cur.get("count") or 1) + 1
            cur["last_seen"] = max(str(cur.get("last_seen") or ""), rec_date)
            for field in ("domain", "context"):
                v = _learned_description(item.get(field), 220)
                if v and not cur.get(field):
                    cur[field] = v
        else:
            term_map[k] = {
                "term": term,
                "domain": _learned_description(item.get("domain"), 80),
                "context": _learned_description(item.get("context"), 220),
                "count": 1,
                "last_seen": rec_date,
            }
            added["terms"] += 1
    learned["terms"] = sorted(term_map.values(), key=lambda x: (int(x.get("count") or 1), str(x.get("last_seen") or "")), reverse=True)[:250]

    ctx_map = {_norm_key(x.get("topic", "")): x for x in (learned.get("active_contexts") or []) if x.get("topic")}
    for item in entities.get("active_contexts", []):
        if not isinstance(item, dict):
            continue
        topic = _learned_label(item.get("topic"), 100)
        summary = _learned_description(item.get("summary"), 220)
        if not topic or not summary:
            continue
        k = _norm_key(topic)
        if k not in ctx_map and not recurrent("active_contexts", topic):
            continue
        prev = ctx_map.get(k)
        if not prev or rec_date >= str(prev.get("last_seen") or ""):
            if k not in ctx_map:
                added["active_contexts"] += 1
            ctx_map[k] = {
                "topic": topic,
                "who": _learned_description(item.get("who"), 120),
                "summary": summary,
                "last_seen": rec_date,
            }
    learned["active_contexts"] = sorted(ctx_map.values(), key=lambda x: str(x.get("last_seen") or ""), reverse=True)[:40]

    corrs = learned.setdefault("corrections", {})
    known_corrections = {_correction_identity(wrong) for wrong in corrs}
    raw_corr = delta.get("corrections") or {}
    if isinstance(raw_corr, dict):
        for wrong, right in raw_corr.items():
            ws, rs = _learned_correction(wrong, right)
            if ws and _correction_identity(ws) not in known_corrections and recurrent("corrections", ws, rs):
                corrs[ws] = rs
                known_corrections.add(_correction_identity(ws))
                added["corrections"] += 1

    if len(pending) > 2048:
        learned["candidate_notes"] = dict(sorted(pending.items(), key=lambda pair: len(pair[1]))[-2048:])
    seen_ids = learned.setdefault("learned_item_ids", [])
    if item_id not in seen_ids:
        seen_ids.append(item_id)
    return added
