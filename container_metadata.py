"""Shared-admin annotations. Docker remains the inventory source; SQLite holds no runtime state."""

import copy
import json

from models import get_db

NODE_ID = "hub-local"
CATEGORIES = {
    "unclassified": "未分类", "customer_production": "客户生产",
    "long_term_test": "长期测试", "development": "开发环境",
    "temporary": "临时验证", "rollback": "历史回滚",
}
RETENTIONS = {
    "unclassified": "未标记", "must_keep": "必须保留",
    "review": "待核对", "cleanup_candidate": "候选清理",
}
DEFAULT = {"category": "unclassified", "retention": "unclassified", "tags": [], "notes": ""}


class MetadataConflict(ValueError):
    pass


def init_container_metadata():
    conn = get_db()
    try:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS container_annotations (
                    node_id TEXT NOT NULL,
                    target_type TEXT NOT NULL CHECK (target_type IN ('project','service','container')),
                    target_key TEXT NOT NULL,
                    metadata TEXT,
                    revision INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (node_id, target_type, target_key)
                )
            """)
    finally:
        conn.close()


def validate_metadata(data):
    if not isinstance(data, dict) or set(data) != set(DEFAULT):
        raise ValueError("仅允许设置用途分类、保留要求、标签和备注")
    if not isinstance(data["category"], str) or data["category"] not in CATEGORIES:
        raise ValueError("请选择有效的用途分类")
    if not isinstance(data["retention"], str) or data["retention"] not in RETENTIONS:
        raise ValueError("请选择有效的保留要求")
    tags = data["tags"]
    if not isinstance(tags, list) or len(tags) > 20 or any(
        not isinstance(tag, str) or not tag.strip() or len(tag) > 40 or not tag.isprintable()
        for tag in tags
    ):
        raise ValueError("标签最多 20 个，每个 1–40 字，不允许控制字符")
    notes = data["notes"]
    if not isinstance(notes, str) or len(notes) > 1000 or any(
        not char.isprintable() and char not in "\n\r\t" for char in notes
    ):
        raise ValueError("备注最多 1000 字，不允许控制字符")
    return {**data, "tags": list(dict.fromkeys(tag.strip() for tag in tags)), "notes": notes.strip()}


def read_annotations():
    conn = get_db()
    try:
        return {(row["target_type"], row["target_key"]): {
            "metadata": json.loads(row["metadata"]) if row["metadata"] else None,
            "revision": row["revision"],
        } for row in conn.execute(
            "SELECT target_type,target_key,metadata,revision FROM container_annotations WHERE node_id=?", (NODE_ID,)
        )}
    finally:
        conn.close()


def save_annotation(target_type, target_key, revision, metadata):
    """Optimistic lock prevents overlapping editors from silently replacing one another."""
    if target_type not in {"project", "service", "container"} or not isinstance(target_key, str) or not 1 <= len(target_key) <= 256:
        raise ValueError("无效的标记对象")
    if type(revision) is not int or revision < 0:
        raise ValueError("无效的编辑版本")
    value = None if metadata is None else json.dumps(validate_metadata(metadata), ensure_ascii=False)
    conn = get_db()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT revision FROM container_annotations WHERE node_id=? AND target_type=? AND target_key=?",
                (NODE_ID, target_type, target_key),
            ).fetchone()
            if (row["revision"] if row else 0) != revision:
                raise MetadataConflict("标记已被其他操作更新，请关闭后重新编辑")
            conn.execute("""
                INSERT INTO container_annotations (node_id,target_type,target_key,metadata,revision)
                VALUES (?,?,?,?,?) ON CONFLICT(node_id,target_type,target_key)
                DO UPDATE SET metadata=excluded.metadata, revision=excluded.revision, updated_at=CURRENT_TIMESTAMP
            """, (NODE_ID, target_type, target_key, value, revision + 1))
    finally:
        conn.close()


def valid_targets(snapshot):
    targets = set()
    for project in snapshot.get("projects", []):
        if project["source"] != "unassigned":
            targets.add(("project", project["key"]))
        for item in project["containers"]:
            targets.add(("container", item["identity"]))
            if item.get("service_key"):
                targets.add(("service", item["service_key"]))
    return targets


def annotate_inventory(snapshot):
    """Overlay current annotations on a copied snapshot, never mutate the collector cache."""
    result = copy.deepcopy(snapshot)
    records = read_annotations()
    empty_record = {"metadata": None, "revision": 0}

    def record(kind, key):
        return copy.deepcopy(records.get((kind, key), empty_record))

    for project in result.get("projects", []):
        own = record("project", project["key"])
        project["annotation_record"] = own
        project["annotation"] = copy.deepcopy(own["metadata"] or DEFAULT)
        for item in project["containers"]:
            service = record("service", item.get("service_key"))
            instance = record("container", item["identity"])
            item["annotation_records"] = {"service": service, "container": instance}
            layers = [("project", own["metadata"]), ("service", service["metadata"]), ("container", instance["metadata"])]
            effective = copy.deepcopy(DEFAULT)
            origin = "none"
            protected = False
            for kind, data in layers:
                if data:
                    effective = copy.deepcopy(data)
                    origin = kind
                    protected = protected or data["retention"] == "must_keep"
            if protected:
                effective["retention"] = "must_keep"
            item["annotation"] = effective
            item["annotation_origin"] = origin
            item["protection_inherited"] = any(data and data["retention"] == "must_keep" for _, data in layers[:-1])
    result["annotation_options"] = {"categories": CATEGORIES, "retentions": RETENTIONS}
    # Orphans are retained, not attached to similarly named containers or automatically removed.
    if result.get("meta", {}).get("has_snapshot") and not result["meta"].get("partial") and not result["meta"].get("stale"):
        targets = valid_targets(result)
        result["annotation_orphans"] = sum(bool(row["metadata"]) and key not in targets for key, row in records.items())
    else:
        result["annotation_orphans"] = None
    return result
