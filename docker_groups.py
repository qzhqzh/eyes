"""User-defined Docker container groups; Eyes-only metadata, never mutates Docker."""

import copy

from container_metadata import NODE_ID, annotate_inventory
from models import get_db

GROUP_COLORS = {
    "indigo": "靛蓝",
    "emerald": "翠绿",
    "amber": "琥珀",
    "rose": "玫红",
    "sky": "天蓝",
    "violet": "紫罗兰",
    "slate": "石板灰",
}
VALID_TARGET_TYPES = {"project", "service", "container"}


class GroupConflict(ValueError):
    """Raised when a Docker group name collides with an existing group."""


class GroupNotFound(LookupError):
    """Raised when a requested Docker group does not exist."""


def init_docker_groups():
    conn = get_db()
    try:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS docker_groups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_id TEXT NOT NULL DEFAULT 'hub-local',
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    color TEXT NOT NULL DEFAULT 'indigo',
                    sort_order INTEGER NOT NULL DEFAULT 100,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(node_id, name)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS docker_group_assignments (
                    node_id TEXT NOT NULL DEFAULT 'hub-local',
                    target_type TEXT NOT NULL CHECK (target_type IN ('project', 'service', 'container')),
                    target_key TEXT NOT NULL,
                    group_id INTEGER REFERENCES docker_groups(id) ON DELETE CASCADE,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (node_id, target_type, target_key)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_docker_group_assignments_group
                ON docker_group_assignments (node_id, group_id)
            """)
    finally:
        conn.close()


def _validate_group_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError("分组信息格式不正确")
    unknown = set(payload) - {"name", "description", "color", "sort_order"}
    if unknown:
        raise ValueError("仅允许设置分组名称、说明、颜色和排序")
    raw_name = payload.get("name")
    if not isinstance(raw_name, str):
        raise ValueError("请输入分组名称")
    name = raw_name.strip()
    if not name or len(name) > 60 or any(not ch.isprintable() for ch in name):
        raise ValueError("分组名称需为 1–60 字，不允许控制字符")
    raw_description = payload.get("description", "")
    if raw_description is None:
        raw_description = ""
    if not isinstance(raw_description, str) or len(raw_description) > 300 or any(
        not ch.isprintable() and ch not in "\n\r\t" for ch in raw_description
    ):
        raise ValueError("分组说明最多 300 字，不允许控制字符")
    description = raw_description.strip()
    color = payload.get("color", "indigo")
    if not isinstance(color, str) or color not in GROUP_COLORS:
        raise ValueError("请选择有效的分组颜色")
    sort_order = payload.get("sort_order", 100)
    if type(sort_order) is not int or not (0 <= sort_order <= 10000):
        raise ValueError("排序值需为 0–10000 的整数")
    return {
        "name": name,
        "description": description,
        "color": color,
        "sort_order": sort_order,
    }


def list_docker_groups():
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT id, name, description, color, sort_order, created_at, updated_at
            FROM docker_groups
            WHERE node_id = ?
            ORDER BY sort_order ASC, LOWER(name) ASC, id ASC
            """,
            (NODE_ID,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _find_name_collision(conn, name, exclude_id=None):
    rows = conn.execute(
        "SELECT id, name FROM docker_groups WHERE node_id = ?",
        (NODE_ID,),
    ).fetchall()
    needle = name.casefold()
    for row in rows:
        if exclude_id is not None and row["id"] == exclude_id:
            continue
        if row["name"].casefold() == needle:
            return True
    return False


def create_docker_group(payload):
    data = _validate_group_payload(payload)
    conn = get_db()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if _find_name_collision(conn, data["name"]):
                raise GroupConflict("已存在同名分组，请换一个名称")
            cursor = conn.execute(
                """
                INSERT INTO docker_groups (node_id, name, description, color, sort_order)
                VALUES (?, ?, ?, ?, ?)
                """,
                (NODE_ID, data["name"], data["description"], data["color"], data["sort_order"]),
            )
            group_id = cursor.lastrowid
            row = conn.execute(
                "SELECT id, name, description, color, sort_order, created_at, updated_at FROM docker_groups WHERE id = ?",
                (group_id,),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def update_docker_group(group_id, payload):
    if type(group_id) is not int or group_id <= 0:
        raise ValueError("无效的分组编号")
    data = _validate_group_payload(payload)
    conn = get_db()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM docker_groups WHERE node_id = ? AND id = ?",
                (NODE_ID, group_id),
            ).fetchone()
            if not existing:
                raise GroupNotFound("分组不存在或已被删除")
            if _find_name_collision(conn, data["name"], exclude_id=group_id):
                raise GroupConflict("已存在同名分组，请换一个名称")
            conn.execute(
                """
                UPDATE docker_groups
                SET name = ?, description = ?, color = ?, sort_order = ?, updated_at = CURRENT_TIMESTAMP
                WHERE node_id = ? AND id = ?
                """,
                (data["name"], data["description"], data["color"], data["sort_order"], NODE_ID, group_id),
            )
            row = conn.execute(
                "SELECT id, name, description, color, sort_order, created_at, updated_at FROM docker_groups WHERE id = ?",
                (group_id,),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def delete_docker_group(group_id):
    if type(group_id) is not int or group_id <= 0:
        raise ValueError("无效的分组编号")
    conn = get_db()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM docker_groups WHERE node_id = ? AND id = ?",
                (NODE_ID, group_id),
            ).fetchone()
            if not existing:
                raise GroupNotFound("分组不存在或已被删除")
            conn.execute(
                "DELETE FROM docker_group_assignments WHERE node_id = ? AND group_id = ?",
                (NODE_ID, group_id),
            )
            conn.execute(
                "DELETE FROM docker_groups WHERE node_id = ? AND id = ?",
                (NODE_ID, group_id),
            )
    finally:
        conn.close()


def read_group_assignments():
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT target_type, target_key, group_id
            FROM docker_group_assignments
            WHERE node_id = ?
            """,
            (NODE_ID,),
        ).fetchall()
        return {(row["target_type"], row["target_key"]): row["group_id"] for row in rows}
    finally:
        conn.close()


def assign_docker_targets(targets, group_id, child_targets=None, clear_mode=False):
    """Assign targets to a group_id (int) or None (explicit ungrouped/clear)."""
    if not isinstance(targets, list) or not (1 <= len(targets) <= 200):
        raise ValueError("请选择 1–200 个容器或项目")
    normalized = []
    for entry in targets:
        if not isinstance(entry, dict):
            raise ValueError("无效的分组对象")
        target_type = entry.get("target_type")
        target_key = entry.get("target_key")
        if (
            not isinstance(target_type, str)
            or target_type not in VALID_TARGET_TYPES
            or not isinstance(target_key, str)
            or not 1 <= len(target_key) <= 256
        ):
            raise ValueError("无效的分组对象标识")
        pair = (target_type, target_key)
        if pair not in normalized:
            normalized.append(pair)
    if group_id is not None and (type(group_id) is not int or group_id <= 0):
        raise ValueError("无效的目标分组")
    normalized_children = []
    if child_targets:
        for pair in child_targets:
            if (
                isinstance(pair, tuple)
                and len(pair) == 2
                and pair[0] in VALID_TARGET_TYPES
                and isinstance(pair[1], str)
                and 1 <= len(pair[1]) <= 256
            ):
                normalized_children.append(pair)

    conn = get_db()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if group_id is not None:
                exists = conn.execute(
                    "SELECT id FROM docker_groups WHERE node_id = ? AND id = ?",
                    (NODE_ID, group_id),
                ).fetchone()
                if not exists:
                    raise GroupNotFound("目标分组不存在或已被删除")
            for target_type, target_key in normalized_children:
                conn.execute(
                    "DELETE FROM docker_group_assignments WHERE node_id = ? AND target_type = ? AND target_key = ?",
                    (NODE_ID, target_type, target_key),
                )
            for target_type, target_key in normalized:
                if group_id is None and (clear_mode or target_type == "project"):
                    conn.execute(
                        "DELETE FROM docker_group_assignments WHERE node_id = ? AND target_type = ? AND target_key = ?",
                        (NODE_ID, target_type, target_key),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO docker_group_assignments (node_id, target_type, target_key, group_id)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(node_id, target_type, target_key)
                        DO UPDATE SET group_id = excluded.group_id, updated_at = CURRENT_TIMESTAMP
                        """,
                        (NODE_ID, target_type, target_key, group_id),
                    )
    finally:
        conn.close()


def _group_summary(containers):
    return {
        "total": len(containers),
        "running": sum(item["state"] == "running" for item in containers),
        "inactive": sum(item["state"] != "running" for item in containers),
        "unhealthy": sum(item["health"] == "unhealthy" for item in containers),
    }


def _card_sort_key(item):
    # Running items with unhealthy first? Better: project name, then running before stopped, then service/name
    return (
        item["project_source"] == "unassigned",
        item["project_name"].casefold(),
        item["state"] != "running",
        (item["service"] or item["name"]).casefold(),
        item["name"].casefold(),
        item["id"],
    )


def build_docker_board(snapshot):
    """Build grouped card-board payload without mutating the underlying collector cache."""
    annotated = annotate_inventory(snapshot)
    groups = list_docker_groups()
    valid_group_ids = {group["id"] for group in groups}
    assignments = read_group_assignments()

    grouped_containers = {group["id"]: [] for group in groups}
    ungrouped_containers = []

    for project in annotated.get("projects", []):
        project_key = project["key"]
        project_has_rule = project["source"] != "unassigned" and ("project", project_key) in assignments
        raw_project_gid = assignments.get(("project", project_key)) if project_has_rule else None
        project_gid = raw_project_gid if raw_project_gid in valid_group_ids else None
        project["group_id"] = project_gid

        for item in project["containers"]:
            card = copy.deepcopy(item)
            card["project_key"] = project_key
            card["project_name"] = project["name"]
            card["project_source"] = project["source"]
            card["project_group_id"] = project_gid
            card.setdefault("ports", [])

            effective_gid = None
            origin = "none"

            if project_gid is not None:
                effective_gid = project_gid
                origin = "project"

            service_key = card.get("service_key")
            if service_key and ("service", service_key) in assignments:
                svc_gid = assignments[("service", service_key)]
                effective_gid = svc_gid if svc_gid in valid_group_ids else None
                origin = "service"

            if ("container", card["identity"]) in assignments:
                ctr_gid = assignments[("container", card["identity"])]
                effective_gid = ctr_gid if ctr_gid in valid_group_ids else None
                origin = "container"

            card["group_id"] = effective_gid
            card["group_origin"] = origin
            # Also reflect group info on the project's container entry for Compose view
            item["group_id"] = effective_gid
            item["group_origin"] = origin
            item["project_key"] = project_key
            item["project_name"] = project["name"]
            item["project_source"] = project["source"]
            item.setdefault("ports", [])

            if effective_gid in grouped_containers:
                grouped_containers[effective_gid].append(card)
            else:
                ungrouped_containers.append(card)

    group_sections = []
    for group in groups:
        items = sorted(grouped_containers[group["id"]], key=_card_sort_key)
        group_sections.append({
            **group,
            "summary": _group_summary(items),
            "containers": items,
        })

    ungrouped_containers.sort(key=_card_sort_key)
    summary = annotated.get("summary")
    if isinstance(summary, dict):
        summary["groups"] = len(group_sections)
        summary["grouped"] = sum(section["summary"]["total"] for section in group_sections)
        summary["ungrouped"] = len(ungrouped_containers)

    annotated["groups"] = group_sections
    annotated["ungrouped"] = {
        "summary": _group_summary(ungrouped_containers),
        "containers": ungrouped_containers,
    }
    annotated["group_colors"] = GROUP_COLORS
    return annotated
