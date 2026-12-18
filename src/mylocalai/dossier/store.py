# -*- coding: utf-8 -*-
"""档案库 SQLite 存储（M1-3）。

设计要点（工作指导 §4.4）：
  - 单文件 SQLite + WAL，单进程使用，不额外加锁层；
  - payload 一律存 JSON 文本，读写经由本模块做 json.dumps/loads 往返；
  - ``schema_version`` + 顺序迁移脚本从第一天就有：每个迁移是一个 (version, sql)
    条目，按序在单个事务里执行并登记到 ``schema_migrations``，重复执行幂等；
  - 旧内存历史 ``_history`` 无可迁移数据（进程内存、重启即失），档案库从零开始。

默认库文件在 ``<项目根>/data/dossier.db``，环境变量 ``DOSSIER_DB_PATH`` 可整路径覆盖；
``data/`` 已进 .gitignore，不入库。
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import unicodedata
import hashlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger("mylocalai.dossier.store")

__all__ = ["SCHEMA_VERSION", "DEFAULT_DB_PATH", "connect", "migrate",
           "DossierStore", "default_db_path", "title_similarity"]

SCHEMA_VERSION = 15

#: 顺序迁移：索引 i 的脚本把库从版本 i 升到 i+1。永不修改已发布的条目，只允许追加。
MIGRATIONS: List[str] = [
    # v1：档案域七表（会话域 sessions/messages/tool_runs 在 M2 的第二个迁移里建）
    """
    CREATE TABLE IF NOT EXISTS dossiers (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at     TEXT NOT NULL,
        updated_at     TEXT NOT NULL,
        title          TEXT NOT NULL DEFAULT '',
        input_text     TEXT NOT NULL DEFAULT '',
        input_kind     TEXT NOT NULL DEFAULT 'text' CHECK (input_kind IN ('text', 'topic')),
        schema_version INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE IF NOT EXISTS conclusions (
        id                   INTEGER PRIMARY KEY AUTOINCREMENT,
        dossier_id           INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
        version              INTEGER NOT NULL,
        label                TEXT NOT NULL DEFAULT '',
        risk_score           REAL,
        confidence           TEXT NOT NULL DEFAULT '',
        evidence_sufficiency TEXT NOT NULL DEFAULT '{}',
        as_of                TEXT NOT NULL DEFAULT '',
        recheck_conditions   TEXT NOT NULL DEFAULT '[]',
        raw_verdict          TEXT NOT NULL DEFAULT '{}',
        created_at           TEXT NOT NULL,
        UNIQUE (dossier_id, version)
    );
    CREATE TABLE IF NOT EXISTS evidence_entries (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        dossier_id  INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
        batch       INTEGER NOT NULL DEFAULT 1,
        url         TEXT NOT NULL DEFAULT '',
        domain      TEXT NOT NULL DEFAULT '',
        domain_tier TEXT NOT NULL DEFAULT '',
        source_kind TEXT NOT NULL DEFAULT '',
        stance      TEXT NOT NULL DEFAULT '',
        title       TEXT NOT NULL DEFAULT '',
        snippet     TEXT NOT NULL DEFAULT '',
        fetched_at  TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_evidence_dossier ON evidence_entries(dossier_id, batch);
    CREATE TABLE IF NOT EXISTS attention_snapshots (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        dossier_id  INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
        taken_at    TEXT NOT NULL,
        x           REAL NOT NULL DEFAULT 0,
        y           REAL NOT NULL DEFAULT 0,
        z           REAL NOT NULL DEFAULT 0,
        e_score     REAL NOT NULL DEFAULT 0,
        profile     TEXT NOT NULL DEFAULT '',
        proxy_flags TEXT NOT NULL DEFAULT '[]'
    );
    CREATE INDEX IF NOT EXISTS idx_attention_dossier ON attention_snapshots(dossier_id, taken_at);
    CREATE TABLE IF NOT EXISTS opinion_profiles (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        dossier_id   INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
        batch        INTEGER NOT NULL DEFAULT 1,
        distribution TEXT NOT NULL DEFAULT '{}',
        summary      TEXT NOT NULL DEFAULT '',
        degraded     INTEGER NOT NULL DEFAULT 0,
        created_at   TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS deep_reads (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        dossier_id    INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
        payload       TEXT NOT NULL DEFAULT '{}',
        degraded      INTEGER NOT NULL DEFAULT 0,
        guard_dropped TEXT NOT NULL DEFAULT '[]',
        created_at    TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS analysis_runs (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        dossier_id INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
        kind       TEXT NOT NULL DEFAULT '',
        status     TEXT NOT NULL DEFAULT '',
        degraded   INTEGER NOT NULL DEFAULT 0,
        duration_s REAL NOT NULL DEFAULT 0,
        requests   INTEGER NOT NULL DEFAULT 0,
        tokens     INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_runs_dossier ON analysis_runs(dossier_id, created_at);
    """,
    # v2：会话域三表（M2）。sessions/messages/tool_runs 与档案域同库不同域。
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        title      TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        archived   INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS messages (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        role        TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system_note')),
        kind        TEXT NOT NULL DEFAULT 'text',
        content     TEXT NOT NULL DEFAULT '',
        tool_run_id INTEGER,
        created_at  TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
    CREATE TABLE IF NOT EXISTS tool_runs (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        dossier_id INTEGER REFERENCES dossiers(id) ON DELETE SET NULL,
        tool       TEXT NOT NULL DEFAULT '',
        args       TEXT NOT NULL DEFAULT '{}',
        status     TEXT NOT NULL DEFAULT '',
        degraded   INTEGER NOT NULL DEFAULT 0,
        duration_s REAL NOT NULL DEFAULT 0,
        requests   INTEGER NOT NULL DEFAULT 0,
        tokens     INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_tool_runs_session ON tool_runs(session_id, id);
    """,
    # v3：声明指纹表（M3-1 谣言库沉淀，§2.5/§6 M3-1）。相似说法"先问再查"的存储面：
    # 每条已核查声明一行，normalized 是规整声明、shingles 是 k-shingle 稳定哈希的
    # JSON 数组（写入时算好，比对时直接读，不在 SQL 里算相似度）。
    # 幂等口径（同 dossier 同 normalized 不重插）由应用层保证（add_claim_fingerprint）。
    """
    CREATE TABLE IF NOT EXISTS claim_fingerprints (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        dossier_id  INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
        normalized  TEXT NOT NULL DEFAULT '',
        shingles    TEXT NOT NULL DEFAULT '[]',
        label       TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_claim_fp_normalized ON claim_fingerprints(normalized);
    """,
    # v4：话术特征 marker 行（L4 参谋）。每档案至多一行（唯一索引），由 record_markers
    # 以 INSERT OR IGNORE 幂等写入；hits 存 JSON（与库内其他 payload 同口径），
    # 分数已在 patterns.scan_markers 扫描时算好，入库只存不算——打分零 LLM、纯函数。
    """
    CREATE TABLE IF NOT EXISTS dossier_markers (
        id                 INTEGER PRIMARY KEY AUTOINCREMENT,
        dossier_id         INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
        risk_hits          TEXT DEFAULT '{}',
        credibility_hits   TEXT DEFAULT '{}',
        marker_points      INTEGER DEFAULT 0,
        credibility_points INTEGER DEFAULT 0,
        created_at         TEXT NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_dossier_markers_dossier ON dossier_markers(dossier_id);
    """,
    # v5: retention classification and first-save expiry. Existing records receive
    # one migration grace period; subsequent writes calculate expiry at insertion.
    """
    ALTER TABLE dossiers ADD COLUMN result_expires_at TEXT;
    ALTER TABLE dossiers ADD COLUMN raw_input_expires_at TEXT;
    ALTER TABLE dossiers ADD COLUMN claim_excerpt TEXT NOT NULL DEFAULT '';
    ALTER TABLE evidence_entries ADD COLUMN cache_expires_at TEXT;
    ALTER TABLE sessions ADD COLUMN raw_input_expires_at TEXT;
    ALTER TABLE messages ADD COLUMN raw_input_expires_at TEXT;
    ALTER TABLE messages ADD COLUMN result_expires_at TEXT;
    ALTER TABLE tool_runs ADD COLUMN input_expires_at TEXT;
    ALTER TABLE tool_runs ADD COLUMN result_expires_at TEXT;
    UPDATE dossiers SET result_expires_at = datetime('now', '+90 days');
    UPDATE dossiers SET raw_input_expires_at = datetime('now', '+30 days')
        WHERE input_text IS NOT NULL AND input_text != '';
    UPDATE evidence_entries SET cache_expires_at = datetime(fetched_at, '+7 days')
        WHERE fetched_at IS NOT NULL AND fetched_at != '';
    UPDATE sessions SET raw_input_expires_at = datetime('now', '+30 days');
    UPDATE messages SET raw_input_expires_at = datetime('now', '+30 days')
        WHERE role IN ('user', 'system_note') AND content IS NOT NULL AND content != '';
    UPDATE messages SET result_expires_at = datetime('now', '+90 days')
        WHERE role = 'assistant' AND content IS NOT NULL AND content != '';
    CREATE INDEX IF NOT EXISTS idx_dossiers_result_expiry ON dossiers(result_expires_at);
    CREATE INDEX IF NOT EXISTS idx_dossiers_input_expiry ON dossiers(raw_input_expires_at);
    CREATE INDEX IF NOT EXISTS idx_evidence_cache_expiry ON evidence_entries(cache_expires_at);
    CREATE INDEX IF NOT EXISTS idx_sessions_input_expiry ON sessions(raw_input_expires_at);
    CREATE INDEX IF NOT EXISTS idx_messages_input_expiry ON messages(raw_input_expires_at);
    CREATE INDEX IF NOT EXISTS idx_messages_result_expiry ON messages(result_expires_at);
    """,
    # v6：用户 Profile 工作区（多档案数据分家 + 角色，2026-11-20）。
    # 存量数据不回迁、不删除：迁移后由 _ensure_default_profile 把所有
    # profile_id IS NULL 的存量会话/档案归属"默认档案"（role=full 不裁剪能力，
    # 旧行为逐位不变）。profiles.role 封闭枚举见 dossier/profiles.py 的 ROLE_*。
    """
    CREATE TABLE IF NOT EXISTS profiles (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        key          TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL DEFAULT '',
        role         TEXT NOT NULL DEFAULT 'full'
                     CHECK (role IN ('layperson', 'analyst', 'monitor', 'full')),
        created_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS app_state (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT ''
    );
    ALTER TABLE sessions ADD COLUMN profile_id INTEGER;
    ALTER TABLE dossiers ADD COLUMN profile_id INTEGER;
    CREATE INDEX IF NOT EXISTS idx_sessions_profile ON sessions(profile_id);
    CREATE INDEX IF NOT EXISTS idx_dossiers_profile ON dossiers(profile_id);
    """,
    # v7：材料批次（专业用户 A · 材料分析，2026-11-20）。一个批次挂 N 条材料，
    # 每条材料一次独立核查并自动建档（dossier_id 可空：未建档/失败即空）。
    # group_id 是"疑似同源"分组号（0=无组）：同组说法各自判定，汇总层合并呈现，
    # 不擅自把不同材料当成同一条谣言。status 语义：
    #   pending/running/ok/error/blocked/not_run（blocked=未授权抓取、not_run=预算用尽）
    """
    CREATE TABLE IF NOT EXISTS batches (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id   INTEGER,
        title        TEXT NOT NULL DEFAULT '',
        source       TEXT NOT NULL DEFAULT 'text'
                     CHECK (source IN ('text', 'file', 'urls')),
        item_count   INTEGER NOT NULL DEFAULT 0,
        ok_count     INTEGER NOT NULL DEFAULT 0,
        failed_count INTEGER NOT NULL DEFAULT 0,
        not_run_count INTEGER NOT NULL DEFAULT 0,
        status       TEXT NOT NULL DEFAULT 'running'
                     CHECK (status IN ('running', 'done', 'partial', 'failed', 'cancelled')),
        summary      TEXT NOT NULL DEFAULT '{}',
        error        TEXT NOT NULL DEFAULT '',
        created_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_batches_profile ON batches(profile_id, created_at);
    CREATE TABLE IF NOT EXISTS batch_items (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id   INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        position   INTEGER NOT NULL,
        raw_text   TEXT NOT NULL DEFAULT '',
        url        TEXT NOT NULL DEFAULT '',
        dossier_id INTEGER REFERENCES dossiers(id) ON DELETE SET NULL,
        status     TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'running', 'ok', 'error', 'blocked', 'not_run')),
        label      TEXT NOT NULL DEFAULT '',
        risk_score REAL,
        error      TEXT NOT NULL DEFAULT '',
        group_id   INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_batch_items_batch ON batch_items(batch_id, position);
    """,
    # v8：领域监测订阅（专业用户 B · 阶段 3，2026-11-20）。每个订阅一个监测档案
    # （dossiers.input_kind='topic'，证据按批次追加、快照进 attention_snapshots），
    # 每轮运行一行 subscription_runs（status：ok/partial/blocked/error；
    # blocked = 外发授权未开，零外发）。
    """
    CREATE TABLE IF NOT EXISTS subscriptions (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id   INTEGER,
        topic        TEXT NOT NULL DEFAULT '',
        keywords     TEXT NOT NULL DEFAULT '[]',
        domains      TEXT NOT NULL DEFAULT '[]',
        frequency_s  INTEGER NOT NULL DEFAULT 3600,
        enabled      INTEGER NOT NULL DEFAULT 1,
        dossier_id   INTEGER REFERENCES dossiers(id) ON DELETE SET NULL,
        last_run_at  TEXT,
        next_run_at  TEXT,
        last_status  TEXT NOT NULL DEFAULT '',
        paused_reason TEXT NOT NULL DEFAULT '',
        created_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_subscriptions_profile ON subscriptions(profile_id);
    CREATE INDEX IF NOT EXISTS idx_subscriptions_due ON subscriptions(enabled, next_run_at);
    CREATE TABLE IF NOT EXISTS subscription_runs (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
        started_at     TEXT NOT NULL,
        finished_at    TEXT NOT NULL DEFAULT '',
        status         TEXT NOT NULL DEFAULT 'running'
                       CHECK (status IN ('running', 'ok', 'partial', 'blocked', 'error')),
        results_count  INTEGER NOT NULL DEFAULT 0,
        new_count      INTEGER NOT NULL DEFAULT 0,
        summary        TEXT NOT NULL DEFAULT '{}',
        error          TEXT NOT NULL DEFAULT '',
        created_at     TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_sub_runs_sub ON subscription_runs(subscription_id, id);
    """,
    # v9：tool_runs 编排分轴列（Agent工作流规格 §3.3，2026-11-22）。tool_runs 逐条
    # ALTER 追加四列，全部可空、旧行不回填（旧调用点不传 → 保持 NULL）：
    #   plan_id/step_id      —— 该 run 对应执行计划与计划内步骤（workflow.plan 展开）；
    #   execution_status     —— 执行轴：running/completed/partial/failed/cancelled/budget_exhausted；
    #   task_status          —— 任务语义出口：needs_clarification/no_factual_claim/
    #                           not_applicable/not_triggered 等，与执行轴分开记。
    # 幂等由 migrate 机制保证（schema_migrations 登记，重复执行跳过）。
    """
    ALTER TABLE tool_runs ADD COLUMN plan_id TEXT;
    ALTER TABLE tool_runs ADD COLUMN step_id TEXT;
    ALTER TABLE tool_runs ADD COLUMN execution_status TEXT;
    ALTER TABLE tool_runs ADD COLUMN task_status TEXT;
    """,
    # v10：监测平台三表（2026-11-24 自 user-profiles-roles 分支提取 platform 包时平移
    # 追加；该分支线内编号为 v9，DDL 逐字未动——platform.store 依赖这些表名与列）。
    # watch_queries 是监控词；feed_entries 是巡检发现的信息流条目（url 唯一约束即
    # 去重第一道闸，result_expires_at 走 results 保留期）；scan_runs 记录每次巡检的
    # 执行状态。建表顺序：scan_runs 先于 feed_entries（后者有 FK 指向前者）。
    """
    CREATE TABLE IF NOT EXISTS scan_runs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at  TEXT NOT NULL,
        finished_at TEXT,
        status      TEXT NOT NULL DEFAULT 'running',
        queries     INTEGER NOT NULL DEFAULT 0,
        candidates  INTEGER NOT NULL DEFAULT 0,
        verified    INTEGER NOT NULL DEFAULT 0,
        degraded    INTEGER NOT NULL DEFAULT 0,
        error       TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS watch_queries (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        query      TEXT NOT NULL UNIQUE,
        enabled    INTEGER NOT NULL DEFAULT 1,
        note       TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS feed_entries (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        query_id      INTEGER NOT NULL REFERENCES watch_queries(id) ON DELETE CASCADE,
        scan_id       INTEGER REFERENCES scan_runs(id) ON DELETE SET NULL,
        title         TEXT NOT NULL DEFAULT '',
        url           TEXT NOT NULL UNIQUE,
        domain        TEXT NOT NULL DEFAULT '',
        domain_tier   TEXT NOT NULL DEFAULT '',
        snippet       TEXT NOT NULL DEFAULT '',
        discovered_at TEXT NOT NULL DEFAULT '',
        e_score       REAL,
        e_prev        REAL,
        risk_level    TEXT NOT NULL DEFAULT 'notice',
        risk_reasons  TEXT NOT NULL DEFAULT '[]',
        verdict_label TEXT NOT NULL DEFAULT '',
        risk_score    REAL,
        dossier_id    INTEGER REFERENCES dossiers(id) ON DELETE SET NULL,
        status        TEXT NOT NULL DEFAULT 'new',
        result_expires_at TEXT,
        created_at    TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_feed_query ON feed_entries(query_id, id);
    CREATE INDEX IF NOT EXISTS idx_feed_risk ON feed_entries(risk_level, id);
    CREATE INDEX IF NOT EXISTS idx_feed_expiry ON feed_entries(result_expires_at);
    """,
    # v11：平台"用户自建信息源" + 监控词领域 + 信息流领域（同上分支线内编号 v10，
    # DDL 逐字未动）。patrol_sources 是用户自建的 RSS/页面源（url 唯一即去重第一道
    # 闸，kind 封闭集由 CHECK 兜底）；patrol_query_sources 是"源 × 监控词"绑定表
    # （复合主键幂等，双外键 CASCADE：删词或删源，绑定行随之消失，不留孤儿）。
    # watch_queries 增 domain（用户手设领域，空串 = 交给自动推断）与
    # inferred_domain/inferred_at（自动推断缓存；用户手改 domain 即由平台层清空，
    # 库里不写触发器，清缓存语义见 platform.store.set_watch_query_domain）。
    # feed_entries 增 topic_domain/topic_domain_source（信息流所属领域及其来源）。
    # 命名注意：feed_entries.domain 自 v10 起就是 **URL 主机域**（runner 写
    # cand.domain），故新领域列另起名 topic_domain，不与该列争名。
    """
    ALTER TABLE watch_queries ADD COLUMN domain TEXT NOT NULL DEFAULT '';
    ALTER TABLE watch_queries ADD COLUMN inferred_domain TEXT NOT NULL DEFAULT '';
    ALTER TABLE watch_queries ADD COLUMN inferred_at TEXT NOT NULL DEFAULT '';
    CREATE TABLE IF NOT EXISTS patrol_sources (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL DEFAULT '',
        url        TEXT NOT NULL UNIQUE,
        kind       TEXT NOT NULL DEFAULT 'rss' CHECK (kind IN ('rss', 'page')),
        enabled    INTEGER NOT NULL DEFAULT 1,
        note       TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS patrol_query_sources (
        query_id  INTEGER NOT NULL REFERENCES watch_queries(id) ON DELETE CASCADE,
        source_id INTEGER NOT NULL REFERENCES patrol_sources(id) ON DELETE CASCADE,
        PRIMARY KEY (query_id, source_id)
    );
    ALTER TABLE feed_entries ADD COLUMN topic_domain TEXT NOT NULL DEFAULT '';
    ALTER TABLE feed_entries ADD COLUMN topic_domain_source TEXT NOT NULL DEFAULT '';
    CREATE INDEX IF NOT EXISTS idx_feed_domain ON feed_entries(topic_domain, id);
    """,
    # v12：巡检报告（巡检报告技能 · 数据层，2026-11-24）。每轮巡检至多一份 LLM
    # 组织的总结报告，scan_id 唯一约束即"一轮一报"——同一 scan_id 重复保存由
    # platform.store.save_report 的 upsert（ON CONFLICT(scan_id) DO UPDATE）
    # 覆盖，不重插、不产生第二轮的第二份报告。
    # 为什么没有 result_expires_at：报告与 scan_runs 同属"巡检元数据"，跟着
    # 巡检轮次走，不计入 feed_entries 那类核查结果的保留期清理（保留期闸门
    # 见 PlatformStore.purge_expired_feed，只扫 feed_entries）。
    # 级联语义：scan_id 外键 ON DELETE CASCADE——删 scan_runs 行（如清理旧
    # 巡检轮次）时，挂在它上面的报告一并消失，不留孤儿行。
    # 不另建索引：scan_id 的 UNIQUE 约束自带唯一索引，查询面（按 scan_id 取、
    # 按 id 倒序取最近报告）都够用。
    """
    CREATE TABLE IF NOT EXISTS scan_reports (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        scan_id    INTEGER NOT NULL UNIQUE REFERENCES scan_runs(id) ON DELETE CASCADE,
        title      TEXT NOT NULL DEFAULT '',
        llm_status TEXT NOT NULL DEFAULT '',
        status     TEXT NOT NULL DEFAULT '',
        payload    TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    """,
    # v13: 深查可观测状态（2026-12-01）。新增字段与既有 feed_entries.status
    # 正交。旧行留空表示历史未知（不根据旧 status 猜测是否触发或完成深查）。
    # 仅记录封闭状态与稳定原因码，不存模型错误、URL、密钥或提示词。
    """
    ALTER TABLE feed_entries ADD COLUMN deep_status TEXT NOT NULL DEFAULT '';
    ALTER TABLE feed_entries ADD COLUMN deep_reason TEXT NOT NULL DEFAULT '';
    """,
    # v14：隐私生命周期 + 会话成本（2026-12-06，修复计划 0.1/0.3/2.1）。
    #   - batch_items.raw_input_expires_at：批次材料原文的 raw-input 到期时间。
    #     旧行留 NULL（历史数据不追溯改写；是否清理由显式清理入口按"已到期"决定，
    #     旧行没有到期时间即视为未到期、不静默删除）。
    #   - turn_costs：每轮成本明细（route/tool/narration/summary 各段 requests/tokens），
    #     (session_id, turn_id) 唯一 —— 同一轮重复记录是 upsert 覆盖，不新增行。
    #     旧会话没有本表行即"旧口径不完整"，读取侧标 complete=false，不补造数字。
    """
    ALTER TABLE batch_items ADD COLUMN raw_input_expires_at TEXT;
    CREATE INDEX IF NOT EXISTS idx_batch_items_input_expiry
        ON batch_items(raw_input_expires_at);
    CREATE TABLE IF NOT EXISTS turn_costs (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        turn_id    TEXT NOT NULL DEFAULT '',
        segments   TEXT NOT NULL DEFAULT '{}',
        requests   INTEGER NOT NULL DEFAULT 0,
        tokens     INTEGER NOT NULL DEFAULT 0,
        complete   INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (session_id, turn_id)
    );
    CREATE INDEX IF NOT EXISTS idx_turn_costs_session ON turn_costs(session_id, id);
    """,
    # v15：信息流时间/存量/深查结论字段（2026-12-18，巡查 P0/P1 修复）。
    #   - 时间三分：published_at（原文发布时间，未知留空串，绝不拿入库时间冒充）、
    #     first_seen_at（本轮首次收录）、last_seen_at（最近一次命中）；旧行回填：
    #     published_at=discovered_at、first_seen_at=created_at、last_seen_at=created_at
    #     （旧库没有更细的时间信息，只能如实回退到已有列）。
    #   - 存量：seen_count（跨轮命中次数，旧行按 1 计）、last_scan_id（最近命中轮次，
    #     旧行留 NULL=历史未知）。
    #   - 深查结论：deep_trigger（触发原因，与 deep_reason 保留结果原因分列）、
    #     verdict_confidence / has_factual_claim / verdict_basis / marker_points
    #     （旧行分别为 '' / NULL / '' / 0，表示历史未知或未计分，不补造）。
    # 回填 UPDATE 在 migrate() 中属 other 类：只在首次入账时执行，重复 migrate
    # 不重放；WHERE 以空值守卫，即使重放也不会覆盖已写入的新值。
    """
    ALTER TABLE feed_entries ADD COLUMN published_at TEXT NOT NULL DEFAULT '';
    ALTER TABLE feed_entries ADD COLUMN first_seen_at TEXT NOT NULL DEFAULT '';
    ALTER TABLE feed_entries ADD COLUMN last_seen_at TEXT NOT NULL DEFAULT '';
    ALTER TABLE feed_entries ADD COLUMN seen_count INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE feed_entries ADD COLUMN last_scan_id INTEGER;
    ALTER TABLE feed_entries ADD COLUMN deep_trigger TEXT NOT NULL DEFAULT '';
    ALTER TABLE feed_entries ADD COLUMN verdict_confidence TEXT NOT NULL DEFAULT '';
    ALTER TABLE feed_entries ADD COLUMN has_factual_claim INTEGER;
    ALTER TABLE feed_entries ADD COLUMN verdict_basis TEXT NOT NULL DEFAULT '';
    ALTER TABLE feed_entries ADD COLUMN marker_points INTEGER NOT NULL DEFAULT 0;
    UPDATE feed_entries SET published_at = discovered_at WHERE published_at = '';
    UPDATE feed_entries SET first_seen_at = created_at WHERE first_seen_at = '';
    UPDATE feed_entries SET last_seen_at = created_at WHERE last_seen_at = '';
    """,
]


def default_db_path() -> Path:
    """项目根/data/dossier.db（DOSSIER_DB_PATH 可整路径覆盖）。"""
    env = os.environ.get("DOSSIER_DB_PATH")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[3] / "data" / "dossier.db"


def connect(db_path: Optional[os.PathLike | str] = None) -> sqlite3.Connection:
    """连接工厂：WAL、外键开启、忙等 5s。跨线程共用时由调用方持锁（DossierStore 已带）。

    传 ":memory:" 得到内存库（测试用）；传目录则自动建目录。
    """
    path = Path(db_path) if db_path is not None else default_db_path()
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _now() -> str:
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _domain_of_url(url: str) -> str:
    """证据行 domain 归一：与 retrieval.sources.normalize_host 同口径（小写、去 www.）。

    落库兜底（P2-11）：调用方没给 domain 时由 URL 现算，旧入口不必逐个改；
    空 URL/坏 URL 解析不出主机时如实返回空串（不猜、不填占位）。
    """
    url = str(url or "").strip()
    if not url:
        return ""
    try:
        from mylocalai.retrieval.sources import normalize_host
        return normalize_host(url)
    except Exception:  # noqa: BLE001  归一化不可用就按"没给"处理，不挡落库
        return ""


def _expiry(days: Optional[int], *, from_time: Optional[str] = None) -> Optional[str]:
    if days is None:
        return None
    from datetime import datetime, timedelta, timezone
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise ValueError("retention days must be a positive integer")
    if from_time:
        try:
            base = datetime.fromisoformat(str(from_time).replace("Z", "+00:00"))
        except ValueError:
            base = datetime.now().astimezone()
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
    else:
        base = datetime.now().astimezone()
    return (base + timedelta(days=days)).astimezone().isoformat(timespec="seconds")


def _dump(value: Any) -> str:
    return json.dumps(value if value is not None else ({} if isinstance(value, dict) else []),
                      ensure_ascii=False)


def _load(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# 隐私清理（修复契约第 3 节）：类别 → 表/列清单
# ---------------------------------------------------------------------------
#: 已到期即清空的 (类别, 表, 列, 到期列)。只清"到期列非空且 <= now"的行，
#: 清空内容同时把到期列置 NULL（幂等：第二次执行不再命中）。
CLEANUP_CLEAR_TARGETS = (
    ("raw_input", "dossiers", "input_text", "raw_input_expires_at"),
    ("raw_input", "sessions", "title", "raw_input_expires_at"),
    ("raw_input", "messages", "content", "raw_input_expires_at"),
    ("raw_input", "tool_runs", "args", "input_expires_at"),
    ("raw_input", "batch_items", "raw_text", "raw_input_expires_at"),
    ("external_cache", "evidence_entries", "snippet", "cache_expires_at"),
    ("results", "messages", "content", "result_expires_at"),
    ("results", "tool_runs", "args", "result_expires_at"),
)
#: results 类别的"结果行"：到期即整行删除（级联删结论/证据等挂靠行）。
CLEANUP_RESULT_DELETE = ("results", "dossiers", "result_expires_at")
#: 各列清空后的落库值（args 是 JSON 列，清成空对象保持形状）。
_CLEANUP_EMPTY = {"args": "{}"}
#: 清理类别（与 core.privacy.DATA_CATEGORIES 同口径；本模块不 import core，避免
#: 依赖方向上的无谓耦合，由测试对拍两处一致）。
_CLEANUP_CATEGORIES = ("raw_input", "external_cache", "results")


def _cleanup_categories(categories: Optional[Iterable[str]]) -> List[str]:
    """归一 category 参数：None=全部；未知类别/非序列 → ValueError（web 转 400）。"""
    if categories is None:
        return list(_CLEANUP_CATEGORIES)
    if isinstance(categories, (str, bytes)):
        raise ValueError("categories 必须是类别数组（如 [\"raw_input\"]）")
    try:
        raw_items = list(categories)
    except TypeError as exc:
        raise ValueError("categories 必须是类别数组（如 [\"raw_input\"]）") from exc
    out: List[str] = []
    for item in raw_items:
        category = str(item or "")
        if category not in _CLEANUP_CATEGORIES:
            raise ValueError(f"未知清理类别: {item!r}（可选 raw_input / external_cache / results）")
        if category not in out:
            out.append(category)
    return out


def _cleanup_now(now: Optional[str]) -> tuple[str, str]:
    """校验 now（必须带时区）→ (as_of 原文, UTC 归一化的比较基准)。"""
    from datetime import datetime, timezone
    current = _now() if now is None else str(now)
    try:
        parsed = datetime.fromisoformat(current.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("now must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("now must include timezone")
    return current, parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 声明指纹的最小实现（M3-1 谣言库，§2.5/§6 M3-1）
# ---------------------------------------------------------------------------
# 算法与 mylocalai/assistant/fingerprint.py 的 normalize_claim/shingles/jaccard
# **逐字节同口径**。不能 import：依赖方向禁 dossier → assistant（见
# tests/test_import_rules.py 的 FORBIDDEN），故在此落一份最小副本；两处一致性由
# tests/test_fingerprint.py 的对拍用例（TestStoreFingerprintParity）锁定，改动必须两处同步。

#: 引导前缀（剥 rumor 话术包装；**按长度降序**——"据网传"先于"网传"尝试）。
_FP_LEAD_PREFIXES = tuple(sorted(
    ("网传", "据网传", "据传", "据说", "听说", "惊爆", "曝"), key=len, reverse=True))
_FP_MAX_PREFIX_STRIPS = 3
#: 缺省 shingle 窗口（与 assistant_rules.json 的 fingerprint.shingle_size 同值）。
FP_DEFAULT_SHINGLE_SIZE = 4


def _fp_normalize(text: Any) -> str:
    """与 assistant.fingerprint.normalize_claim 同口径：NFKC/小写/去标点空白/剥引导前缀。"""
    try:
        s = unicodedata.normalize("NFKC", str(text or ""))
    except Exception:  # noqa: BLE001
        return ""
    s = s.lower()
    s = "".join(ch for ch in s if ch.isalnum())
    for _ in range(_FP_MAX_PREFIX_STRIPS):
        stripped = False
        for prefix in _FP_LEAD_PREFIXES:
            if s.startswith(prefix) and len(s) > len(prefix):
                s = s[len(prefix):]
                stripped = True
                break
        if not stripped:
            break
    return s


def _fp_stable_hash(text: str) -> int:
    """与 assistant.fingerprint._stable_hash 同口径（blake2b 8B，跨进程稳定）。"""
    return int.from_bytes(hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest(), "big")


def _fp_shingle_hashes(text: str, k: int = FP_DEFAULT_SHINGLE_SIZE) -> frozenset:
    """与 assistant.fingerprint.shingles 同口径（短文本整串一个 shingle，空文本空集）。"""
    s = str(text or "")
    try:
        k = int(k)
    except (TypeError, ValueError):
        k = FP_DEFAULT_SHINGLE_SIZE
    if k <= 0:
        k = FP_DEFAULT_SHINGLE_SIZE
    if not s:
        return frozenset()
    if len(s) < k:
        return frozenset({_fp_stable_hash(s)})
    return frozenset(_fp_stable_hash(s[i:i + k]) for i in range(len(s) - k + 1))


def _fp_jaccard(a: Any, b: Any) -> float:
    """与 assistant.fingerprint.jaccard 同口径（空集按 0.0，坏输入按 0.0，不抛）。"""
    try:
        sa = frozenset(a) if a is not None else frozenset()
        sb = frozenset(b) if b is not None else frozenset()
    except TypeError:
        return 0.0
    if not sa or not sb:
        return 0.0
    union = len(sa | sb)
    if union == 0:
        return 0.0
    return len(sa & sb) / union


def title_similarity(a: Any, b: Any) -> float:
    """两条标题的指纹相似度（0-1）。**纯函数、永不抛**（坏输入按 0.0）。

    供 platform 候选去重使用（同一事件多家转载的标题近似判定）；与
    assistant.fingerprint 的 normalize/shingles/jaccard 逐字节同口径，一致性由
    tests/test_fingerprint.py 的对拍用例锁定——改动必须两处同步。
    """
    try:
        na = _fp_normalize(a)
        nb = _fp_normalize(b)
        if not na or not nb:
            return 0.0
        return _fp_jaccard(_fp_shingle_hashes(na), _fp_shingle_hashes(nb))
    except Exception:  # noqa: BLE001  相似度是增益层，任何意外按"不相似"
        return 0.0


#: 迁移脚本里的 ALTER TABLE ... ADD COLUMN（表名/列名取标识符，供实态核对用）。
_STMT_ALTER_RE = re.compile(
    r"ALTER\s+TABLE\s+[\"'`\[]?(\w+)[\"'`\]]?\s+ADD\s+COLUMN\s+[\"'`\[]?(\w+)",
    re.IGNORECASE)
#: CREATE TABLE [IF NOT EXISTS] <name>（…）。
_STMT_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"'`\[]?(\w+)", re.IGNORECASE)
#: CREATE [UNIQUE] INDEX [IF NOT EXISTS] <name> ON …。
_STMT_CREATE_INDEX_RE = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"'`\[]?(\w+)",
    re.IGNORECASE)


def _split_statements(script: str) -> List[str]:
    """迁移脚本 → 语句清单（去注释行、去空语句；脚本内无字符串分号，可直接切）。"""
    lines = [ln for ln in (script or "").splitlines() if not ln.strip().startswith("#")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                       (table,)).fetchone()
    return row is not None


def _index_exists(conn: sqlite3.Connection, index: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                       (index,)).fetchone()
    return row is not None


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f'PRAGMA table_info("{table}")'))


def _statement_kind(stmt: str) -> str:
    """语句分类：alter / create_table / create_index / other（UPDATE 回填等）。"""
    for kind, pattern in (("alter", _STMT_ALTER_RE),
                          ("create_table", _STMT_CREATE_TABLE_RE),
                          ("create_index", _STMT_CREATE_INDEX_RE)):
        if pattern.match(stmt):
            return kind
    return "other"


def _statement_present(conn: sqlite3.Connection, stmt: str) -> bool:
    """语句的 DDL 效果是否已在场（other 类不可判定，按不在场）。"""
    kind = _statement_kind(stmt)
    if kind == "alter":
        m = _STMT_ALTER_RE.match(stmt)
        return _column_exists(conn, m.group(1), m.group(2))
    if kind == "create_table":
        return _table_exists(conn, _STMT_CREATE_TABLE_RE.match(stmt).group(1))
    if kind == "create_index":
        return _index_exists(conn, _STMT_CREATE_INDEX_RE.match(stmt).group(1))
    return False


def migrate(conn: sqlite3.Connection) -> int:
    """把库迁到 SCHEMA_VERSION；返回应用了的迁移数。幂等，可重复调用。

    判定是**双重的**：版本账本（schema_migrations）+ schema 实态核对。只信账本
    会在两种真实事故上失灵——① 发布线重编号过迁移序号（2026-11-24 提取监测平台
    数据层：分支线内 v6=平台三表 / v7=领域列，主线把 profiles / batches 插成
    v6 / v7，老库「账记了 v6 但 profiles 表根本没建」）；② 执行中途进程被杀
    （executescript 的 DDL 每条自提交，版本行还没写上，「没入账但已建」）。
    对策：
      - 入账且效果齐全 → 跳过（健康快路径，零写入）；
      - 入账但有效果缺席 → 只补跑缺席的 DDL，**不重放 UPDATE 回填**（数据动作
        只随脚本首次执行施加一次，重复跑会覆盖已回填的值）；
      - 未入账 → 逐语句执行，效果已在场的跳过（重编号后重跑不再炸
        duplicate column name）。
    """
    conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                        version    INTEGER PRIMARY KEY,
                        applied_at TEXT NOT NULL)""")
    done = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
    applied = 0
    for i, script in enumerate(MIGRATIONS, start=1):
        stmts = _split_statements(script)
        if i in done:
            missing = [s for s in stmts
                       if _statement_kind(s) != "other" and not _statement_present(conn, s)]
            if not missing:
                continue
            with conn:
                for stmt in missing:
                    conn.execute(stmt)
            applied += 1
            logger.warning("迁移 v%d 已入账但 schema 有缺（%d 条语句不在场），"
                           "按缺失项补跑；UPDATE 回填不重放", i, len(missing))
            continue
        with conn:
            for stmt in stmts:
                if _statement_kind(stmt) != "other" and _statement_present(conn, stmt):
                    continue               # 效果已在场：跳过，不重复施加
                conn.execute(stmt)
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                         (i, _now()))
        applied += 1
        logger.info("迁移 v%d 首次应用（%d 条语句）", i, len(stmts))
    _ensure_default_profile(conn)
    return applied


def _ensure_default_profile(conn: sqlite3.Connection) -> int:
    """幂等确保 Profile 工作区可用（v6 迁移的 Python 侧收尾，每次 migrate 都跑）。

    做三件事，全部幂等：
      1. 一个档案都没有 → 建"默认档案"（key='default'，role='full' 不裁剪能力）；
      2. profile_id IS NULL 的存量会话/档案 → 归属最老的档案（v6 之前的全部数据）；
      3. app_state 的 active_profile_id 缺失或指向已删除的档案 → 重置为最老的档案。

    单独成函数而不是塞进迁移 SQL：时间戳要用 _now()（与全库其他行同格式同时区），
    且"删掉最后一个档案后被重新打开"这类运行期场景也要能自愈——自愈逻辑放代码里
    才能随 ProfileStore 的删除保护一起演进。
    """
    with conn:
        row = conn.execute("SELECT id FROM profiles ORDER BY id LIMIT 1").fetchone()
        if row is None:
            now = _now()
            cur = conn.execute(
                "INSERT INTO profiles (key, display_name, role, created_at, updated_at)"
                " VALUES ('default', '默认档案', 'full', ?, ?)", (now, now))
            default_id = int(cur.lastrowid)
        else:
            default_id = int(row["id"])
        conn.execute("UPDATE sessions SET profile_id = ? WHERE profile_id IS NULL",
                     (default_id,))
        conn.execute("UPDATE dossiers SET profile_id = ? WHERE profile_id IS NULL",
                     (default_id,))
        active = conn.execute(
            "SELECT value FROM app_state WHERE key = 'active_profile_id'").fetchone()
        valid = False
        if active is not None:
            try:
                valid = conn.execute("SELECT 1 FROM profiles WHERE id = ?",
                                     (int(str(active["value"])),)).fetchone() is not None
            except (TypeError, ValueError):
                valid = False
        if not valid:
            conn.execute(
                "INSERT INTO app_state (key, value) VALUES ('active_profile_id', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(default_id),))
    return default_id


class DossierStore:
    """档案域存储的读写门面（七张业务表 + 声明指纹表）。线程安全：内部一把写锁 + 独立连接（WAL 单写者）。

    方法分三类：
      - 档案本体：create / get / touch / list / delete
      - 结论（版本化）：add_conclusion（自动取下一版本号）/ conclusions
      - 章节/批次数据：add_evidence / evidence、add_snapshot / snapshots、
        add_opinions / opinions、add_deep_read / deep_reads、add_run / runs
      - 声明指纹（M3-1 谣言库）：add_claim_fingerprint（幂等沉淀）/
        find_fingerprints（相似召回）/ claims_for_dossier
      - 话术特征（L4 参谋）：record_markers（一档案一行，幂等落 marker 行）
    """

    def __init__(self, db_path: Optional[os.PathLike | str] = None) -> None:
        self._conn = connect(db_path)
        self._lock = threading.RLock()
        with self._lock:
            migrate(self._conn)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def active_profile_id(self) -> int:
        """当前激活的档案工作区 id（v6）；库异常时返 0（调用方按"不过滤"降级）。"""
        from mylocalai.dossier.profiles import active_profile_id
        try:
            with self._lock:
                return active_profile_id(self._conn)
        except Exception:  # noqa: BLE001  激活态读失败不拖垮调用方
            return 0

    # ---- 档案本体 ----

    def create_dossier(self, title: str, input_text: str, input_kind: str = "text", *,
                       claim_excerpt: str = "", save_result: bool = True,
                       result_retention_days: Optional[int] = None,
                       save_raw_input: bool = True,
                       raw_input_retention_days: Optional[int] = None,
                       profile_id: Optional[int] = None) -> int:
        assert input_kind in ("text", "topic"), f"input_kind 非法: {input_kind}"
        now = _now()
        saved_input = str(input_text or "") if save_raw_input else ""
        result_expiry = _expiry(result_retention_days) if save_result else None
        input_expiry = _expiry(raw_input_retention_days) if save_raw_input and saved_input else None
        if profile_id is None:
            # v6 多 Profile 分家：未显式指定 → 归当前激活档案（与 SessionStore
            # create_session 同口径）。直接调 store 的调用方（脚本/测试）因此
            # 也不会落到"无归属"的档案上。
            from mylocalai.dossier.profiles import active_profile_id
            with self._lock:
                resolved = active_profile_id(self._conn)
            profile_id = resolved if resolved > 0 else None
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO dossiers (created_at, updated_at, title, input_text, input_kind,"
                " result_expires_at, raw_input_expires_at, claim_excerpt, profile_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now, now, str(title or ""), saved_input, input_kind, result_expiry, input_expiry,
                 str(claim_excerpt or "") if save_result else "",
                 int(profile_id) if profile_id is not None else None))
            return int(cur.lastrowid)

    def get_dossier(self, dossier_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM dossiers WHERE id = ?", (dossier_id,)).fetchone()
        return dict(row) if row else None

    def touch_dossier(self, dossier_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE dossiers SET updated_at = ? WHERE id = ?",
                               (_now(), dossier_id))

    def list_dossiers(self, query: str = "", limit: int = 50,
                      profile_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """按 updated_at 倒序列档案；query 非空时对 title/input_text 做 LIKE 过滤。

        profile_id 非 None 时只列该档案工作区的数据（多 Profile 分家）；None 时
        不过滤（程序内部/迁移路径的全库视图，与加参数前逐位一致）。
        """
        like = f"%{query}%"
        sql = ("SELECT id, created_at, updated_at, title, input_kind, schema_version"
               " FROM dossiers")
        args: List[Any] = []
        where: List[str] = []
        if profile_id is not None:
            where.append("profile_id = ?")
            args.append(int(profile_id))
        if query:
            where.append("(title LIKE ? OR input_text LIKE ?)")
            args += [like, like]
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def delete_dossier(self, dossier_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM dossiers WHERE id = ?", (dossier_id,))
            return cur.rowcount > 0

    def purge_expired(self, *, now: Optional[str] = None) -> Dict[str, int]:
        """Idempotently purge expired data by category; preserve other categories.

        Result expiry deletes the dossier and cascaded result rows. Raw-input expiry
        clears dossier input_text, session title, user message content, tool args and
        batch material raw_text. External-cache expiry clears only evidence snippets,
        retaining source/stance metadata. Physical WAL and backup reclamation remains
        an operator retention/checkpoint responsibility.
        """
        _current, current_utc = _cleanup_now(now)
        stats = {"results_deleted": 0, "input_rows_cleared": 0,
                 "batch_input_rows_cleared": 0, "cache_rows_cleared": 0}
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM dossiers WHERE result_expires_at IS NOT NULL "
                "AND julianday(replace(result_expires_at, 'Z', '+00:00')) <= julianday(?)",
                (current_utc,))
            stats["results_deleted"] = cur.rowcount
            cur = self._conn.execute(
                "UPDATE dossiers SET input_text='', raw_input_expires_at=NULL "
                "WHERE raw_input_expires_at IS NOT NULL "
                "AND julianday(replace(raw_input_expires_at, 'Z', '+00:00')) <= julianday(?)",
                (current_utc,))
            stats["input_rows_cleared"] += cur.rowcount
            cur = self._conn.execute(
                "UPDATE messages SET content='', raw_input_expires_at=NULL "
                "WHERE raw_input_expires_at IS NOT NULL "
                "AND julianday(replace(raw_input_expires_at, 'Z', '+00:00')) <= julianday(?)",
                (current_utc,))
            stats["input_rows_cleared"] += cur.rowcount
            cur = self._conn.execute(
                "UPDATE sessions SET title='', raw_input_expires_at=NULL "
                "WHERE raw_input_expires_at IS NOT NULL "
                "AND julianday(replace(raw_input_expires_at, 'Z', '+00:00')) <= julianday(?)",
                (current_utc,))
            stats["input_rows_cleared"] += cur.rowcount
            cur = self._conn.execute(
                "UPDATE messages SET content='', result_expires_at=NULL "
                "WHERE result_expires_at IS NOT NULL "
                "AND julianday(replace(result_expires_at, 'Z', '+00:00')) <= julianday(?)",
                (current_utc,))
            stats["results_deleted"] += cur.rowcount
            cur = self._conn.execute(
                "UPDATE tool_runs SET args='{}', input_expires_at=NULL "
                "WHERE input_expires_at IS NOT NULL "
                "AND julianday(replace(input_expires_at, 'Z', '+00:00')) <= julianday(?)",
                (current_utc,))
            stats["input_rows_cleared"] += cur.rowcount
            cur = self._conn.execute(
                "UPDATE tool_runs SET args='{}', result_expires_at=NULL "
                "WHERE result_expires_at IS NOT NULL "
                "AND julianday(replace(result_expires_at, 'Z', '+00:00')) <= julianday(?)",
                (current_utc,))
            stats["results_deleted"] += cur.rowcount
            cur = self._conn.execute(
                "UPDATE evidence_entries SET snippet='', cache_expires_at=NULL "
                "WHERE cache_expires_at IS NOT NULL "
                "AND julianday(replace(cache_expires_at, 'Z', '+00:00')) <= julianday(?)",
                (current_utc,))
            stats["cache_rows_cleared"] = cur.rowcount
            # BUG-01：批次材料原文此前不参与到期清理，关闭保存开关也无法回收。
            # 旧库可能缺列（未迁到 v14 的手工库）——缺失即跳过，不 500。
            if _column_exists(self._conn, "batch_items", "raw_text") and \
                    _column_exists(self._conn, "batch_items", "raw_input_expires_at"):
                cur = self._conn.execute(
                    "UPDATE batch_items SET raw_text='', raw_input_expires_at=NULL "
                    "WHERE raw_input_expires_at IS NOT NULL "
                    "AND julianday(replace(raw_input_expires_at, 'Z', '+00:00')) <= julianday(?)",
                    (current_utc,))
                stats["batch_input_rows_cleared"] += cur.rowcount
        return stats

    # ---- 隐私清理预览 / 执行（修复契约第 3 节；逐表计数、只清到期行、幂等） ----

    def _cleanup_counts(self, current_utc: str, categories: List[str]):
        """扫一遍到期行（不改数据）→ (tables, totals, skipped)。逐表缺表/缺列即跳过。"""
        tables: List[Dict[str, Any]] = []
        skipped: List[Dict[str, str]] = []
        totals = {category: 0 for category in categories}

        def _missing(table: str, *columns: str) -> bool:
            return (not _table_exists(self._conn, table)
                    or any(not _column_exists(self._conn, table, column) for column in columns))

        for category, table, column, expiry in CLEANUP_CLEAR_TARGETS:
            if category not in categories:
                continue
            if _missing(table, column, expiry):
                skipped.append({"table": table, "column": column, "category": category,
                                "reason": "旧库缺表或缺列，已跳过"})
                continue
            expired = self._conn.execute(
                f'SELECT COUNT(*) AS n FROM "{table}" WHERE "{expiry}" IS NOT NULL '
                f"AND julianday(replace(\"{expiry}\", 'Z', '+00:00')) <= julianday(?)",
                (current_utc,)).fetchone()["n"]
            total = self._conn.execute(f'SELECT COUNT(*) AS n FROM "{table}"').fetchone()["n"]
            tables.append({"table": table, "column": column, "category": category,
                           "expired_rows": int(expired), "total_rows": int(total)})
            totals[category] += int(expired)
        category, table, expiry = CLEANUP_RESULT_DELETE
        if category in categories:
            if _missing(table, expiry):
                skipped.append({"table": table, "column": "result", "category": category,
                                "reason": "旧库缺表或缺列，已跳过"})
            else:
                expired = self._conn.execute(
                    f'SELECT COUNT(*) AS n FROM "{table}" WHERE "{expiry}" IS NOT NULL '
                    f"AND julianday(replace(\"{expiry}\", 'Z', '+00:00')) <= julianday(?)",
                    (current_utc,)).fetchone()["n"]
                total = self._conn.execute(f'SELECT COUNT(*) AS n FROM "{table}"').fetchone()["n"]
                tables.append({"table": table, "column": "result", "category": category,
                               "expired_rows": int(expired), "total_rows": int(total)})
                totals[category] += int(expired)
        return tables, totals, skipped

    def cleanup_preview(self, *, now: Optional[str] = None,
                        categories: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        """隐私清理预览（dry_run）：返回逐表 `expired_rows/total_rows` 与分类合计。

        只读：不删行、不清内容、不建/删表。旧库缺表/缺列的表进入 `skipped`
        而非报错；`categories` 未知 → ValueError（web 层转 400）。
        """
        as_of, current_utc = _cleanup_now(now)
        selected = _cleanup_categories(categories)
        with self._lock:
            tables, totals, skipped = self._cleanup_counts(current_utc, selected)
        return {"as_of": as_of, "dry_run": True, "tables": tables,
                "totals": totals, "skipped": skipped}

    def cleanup_expired(self, *, now: Optional[str] = None,
                        categories: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        """执行隐私清理：只清已到期行，幂等（第二次全 0），不删库/WAL。

        返回与 cleanup_preview 同结构（`dry_run=False`）+ `removed`（逐表实际
        清理行数；同一张表跨类别命中时相加）。执行前先做一次同口径预览：`tables`
        里的 `expired_rows` 是"执行前目标数"，便于前端对账。
        """
        as_of, current_utc = _cleanup_now(now)
        selected = _cleanup_categories(categories)
        with self._lock, self._conn:
            tables, totals, skipped = self._cleanup_counts(current_utc, selected)
            removed: Dict[str, int] = {}
            for category, table, column, expiry in CLEANUP_CLEAR_TARGETS:
                if category not in selected:
                    continue
                if not (_table_exists(self._conn, table)
                        and _column_exists(self._conn, table, column)
                        and _column_exists(self._conn, table, expiry)):
                    continue
                empty = _CLEANUP_EMPTY.get(column, "")
                cur = self._conn.execute(
                    f'UPDATE "{table}" SET "{column}" = ?, "{expiry}" = NULL '
                    f'WHERE "{expiry}" IS NOT NULL '
                    f"AND julianday(replace(\"{expiry}\", 'Z', '+00:00')) <= julianday(?)",
                    (empty, current_utc))
                removed[table] = removed.get(table, 0) + cur.rowcount
            # results 的"结果行"整行删除放最后：先清挂靠列，removed 计数才与预览对得上。
            category, table, expiry = CLEANUP_RESULT_DELETE
            if category in selected and _table_exists(self._conn, table) \
                    and _column_exists(self._conn, table, expiry):
                cur = self._conn.execute(
                    f'DELETE FROM "{table}" WHERE "{expiry}" IS NOT NULL '
                    f"AND julianday(replace(\"{expiry}\", 'Z', '+00:00')) <= julianday(?)",
                    (current_utc,))
                removed[table] = removed.get(table, 0) + cur.rowcount
        return {"as_of": as_of, "dry_run": False, "tables": tables,
                "totals": totals, "removed": removed, "skipped": skipped}


    # ---- 结论（版本化） ----

    def add_conclusion(self, dossier_id: int, label: str, risk_score: Optional[float],
                       confidence: str = "", evidence_sufficiency: Optional[Dict] = None,
                       as_of: str = "", recheck_conditions: Optional[Iterable[str]] = None,
                       raw_verdict: Optional[Dict] = None,
                       result_retention_days: Optional[int] = None) -> int:
        """追加下一版本结论；返回版本号。调用方随后应 touch 档案。"""
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM conclusions WHERE dossier_id = ?",
                (dossier_id,)).fetchone()
            version = int(row["v"]) + 1
            self._conn.execute(
                "INSERT INTO conclusions (dossier_id, version, label, risk_score, confidence,"
                " evidence_sufficiency, as_of, recheck_conditions, raw_verdict, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (dossier_id, version, str(label or ""), risk_score, str(confidence or ""),
                 _dump(evidence_sufficiency), str(as_of or ""),
                 _dump(list(recheck_conditions or [])), _dump(raw_verdict), _now()))
            if result_retention_days is not None:
                expiry = _expiry(result_retention_days)
                self._conn.execute(
                    "UPDATE dossiers SET result_expires_at = COALESCE(result_expires_at, ?) WHERE id = ?",
                    (expiry, dossier_id))
            return version

    def conclusions(self, dossier_id: int) -> List[Dict[str, Any]]:
        """全部版本，version 升序；JSON 字段已还原。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM conclusions WHERE dossier_id = ? ORDER BY version",
                (dossier_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["evidence_sufficiency"] = _load(d["evidence_sufficiency"], {})
            d["recheck_conditions"] = _load(d["recheck_conditions"], [])
            d["raw_verdict"] = _load(d["raw_verdict"], {})
            out.append(d)
        return out

    def latest_conclusion(self, dossier_id: int) -> Optional[Dict[str, Any]]:
        cs = self.conclusions(dossier_id)
        return cs[-1] if cs else None

    # ---- 章节与批次数据 ----

    def add_evidence(self, dossier_id: int, batch: int, entries: List[Dict[str, Any]], *,
                     save_external_cache: bool = True,
                     cache_retention_days: Optional[int] = None) -> int:
        rows = []
        for entry in entries:
            fetched_at = str(entry.get("fetched_at", ""))
            snippet = str(entry.get("snippet", "")) if save_external_cache else ""
            expiry = (_expiry(cache_retention_days, from_time=fetched_at)
                      if save_external_cache and cache_retention_days is not None else None)
            url = str(entry.get("url", ""))
            # P2-11：domain 缺省时由 URL 现算（与 normalize_host 同口径）；已给
            # domain 的调用方原样保留，空 URL/坏 URL 安全留空。
            domain = str(entry.get("domain", "")).strip() or _domain_of_url(url)
            rows.append((dossier_id, int(batch), url,
                         domain, str(entry.get("domain_tier", "")),
                         str(entry.get("source_kind", "")), str(entry.get("stance", "")),
                         str(entry.get("title", "")), snippet, fetched_at, expiry))
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO evidence_entries (dossier_id, batch, url, domain, domain_tier,"
                " source_kind, stance, title, snippet, fetched_at, cache_expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            return len(rows)

    def evidence(self, dossier_id: int, batch: Optional[int] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM evidence_entries WHERE dossier_id = ?"
        args: List[Any] = [dossier_id]
        if batch is not None:
            sql += " AND batch = ?"
            args.append(int(batch))
        sql += " ORDER BY batch, id"
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def add_snapshot(self, dossier_id: int, x: float, y: float, z: float, e_score: float,
                     profile: str = "", proxy_flags: Optional[List] = None,
                     taken_at: str = "") -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO attention_snapshots (dossier_id, taken_at, x, y, z, e_score,"
                " profile, proxy_flags) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (dossier_id, taken_at or _now(), float(x), float(y), float(z), float(e_score),
                 str(profile or ""), _dump(list(proxy_flags or []))))
            return int(cur.lastrowid)

    def snapshots(self, dossier_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM attention_snapshots WHERE dossier_id = ? ORDER BY taken_at, id",
                (dossier_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["proxy_flags"] = _load(d["proxy_flags"], [])
            out.append(d)
        return out

    def add_opinions(self, dossier_id: int, batch: int, distribution: Dict[str, Any],
                     summary: str = "", degraded: bool = False) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO opinion_profiles (dossier_id, batch, distribution, summary,"
                " degraded, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (dossier_id, int(batch), _dump(distribution), str(summary or ""),
                 1 if degraded else 0, _now()))
            return int(cur.lastrowid)

    def opinions(self, dossier_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM opinion_profiles WHERE dossier_id = ? ORDER BY batch, id",
                (dossier_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["distribution"] = _load(d["distribution"], {})
            d["degraded"] = bool(d["degraded"])
            out.append(d)
        return out

    def add_deep_read(self, dossier_id: int, payload: Dict[str, Any], degraded: bool = False,
                      guard_dropped: Optional[List] = None) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO deep_reads (dossier_id, payload, degraded, guard_dropped, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (dossier_id, _dump(payload), 1 if degraded else 0, _dump(list(guard_dropped or [])),
                 _now()))
            return int(cur.lastrowid)

    def deep_reads(self, dossier_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM deep_reads WHERE dossier_id = ? ORDER BY id",
                (dossier_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = _load(d["payload"], {})
            d["guard_dropped"] = _load(d["guard_dropped"], [])
            d["degraded"] = bool(d["degraded"])
            out.append(d)
        return out

    def add_run(self, dossier_id: int, kind: str, status: str, degraded: bool = False,
                duration_s: float = 0.0, requests: int = 0, tokens: int = 0) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO analysis_runs (dossier_id, kind, status, degraded, duration_s,"
                " requests, tokens, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (dossier_id, str(kind or ""), str(status or ""), 1 if degraded else 0,
                 float(duration_s), int(requests), int(tokens), _now()))
            return int(cur.lastrowid)

    def runs(self, dossier_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM analysis_runs WHERE dossier_id = ? ORDER BY id",
                (dossier_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["degraded"] = bool(d["degraded"])
            out.append(d)
        return out

    # ---- 声明指纹（M3-1 谣言库沉淀；表结构见 MIGRATIONS v3） ----

    def add_claim_fingerprint(self, dossier_id: int, text: str, label: str = "",
                              k: int = FP_DEFAULT_SHINGLE_SIZE) -> int:
        """沉淀一条声明指纹（幂等）：同 dossier 同 normalized 不重插，返回行 id。

        调用方（loop）在核查结论落库成功后调用：dossier_id 是承载结论的档案，
        text 是**原文**（归一化在本方法内做，调用方传原文即可），label 透传结论标签。
        k 须与写入库的 shingles 口径一致（shingle_size 改动只影响之后新沉淀的行，
        旧行不迁移——个人库量级下可接受；必要时删档重查会自动重新沉淀）。
        """
        normalized = _fp_normalize(text)
        if not normalized:
            return 0   # 规整后为空（如纯标点）没有可比对性：如实不沉淀，返回 0
        shingle_list = sorted(_fp_shingle_hashes(normalized, k))
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id FROM claim_fingerprints WHERE dossier_id = ? AND normalized = ?",
                (int(dossier_id), normalized)).fetchone()
            if row:
                return int(row["id"])
            cur = self._conn.execute(
                "INSERT INTO claim_fingerprints (dossier_id, normalized, shingles, label,"
                " created_at) VALUES (?, ?, ?, ?, ?)",
                (int(dossier_id), normalized, _dump(shingle_list), str(label or ""), _now()))
            return int(cur.lastrowid)

    def find_fingerprints(self, query_text: str, threshold: float, limit: int = 5,
                          k: int = FP_DEFAULT_SHINGLE_SIZE,
                          profile_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """相似声明召回：返回 Jaccard ≥ threshold 的行，按分数降序、最多 limit 条。

        规模假设（注释即契约）：本库是**单机个人档案库**，已核查声明量级在千条以内，
        全表读出后在内存算 Jaccard 足够（<10ms/千条）；若未来上万条再换倒排索引，
        不预先建。查询侧归一化/shingle 与写入侧同用 _fp_* 最小副本（对拍锁定）。

        返回行形状：{id, dossier_id, normalized, label, created_at, score}；
        库故障由调用方处理（本方法不吞异常——调用方的指纹闸对故障按"不命中"降级）。
        """
        query_norm = _fp_normalize(query_text)
        if not query_norm:
            return []
        query_shingles = _fp_shingle_hashes(query_norm, k)
        if not query_shingles:
            return []
        th = float(threshold)
        # profile_id 非 None 时只召回该档案工作区沉淀的指纹（多 Profile 分家：
        # 别的工作区查过的说法不该在这里被秒回）；None 时不过滤（逐位不变）。
        sql = ("SELECT f.id AS id, f.dossier_id AS dossier_id, f.normalized AS normalized,"
               " f.shingles AS shingles, f.label AS label, f.created_at AS created_at"
               " FROM claim_fingerprints f")
        args: List[Any] = []
        if profile_id is not None:
            sql += " JOIN dossiers d ON d.id = f.dossier_id WHERE d.profile_id = ?"
            args.append(int(profile_id))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        hits: List[Dict[str, Any]] = []
        for r in rows:
            stored = _load(r["shingles"], [])
            if not isinstance(stored, list):
                continue
            score = _fp_jaccard(query_shingles, stored)
            if score >= th:
                hits.append({"id": int(r["id"]), "dossier_id": int(r["dossier_id"]),
                             "normalized": str(r["normalized"] or ""),
                             "label": str(r["label"] or ""),
                             "created_at": str(r["created_at"] or ""),
                             "score": score})
        hits.sort(key=lambda h: (-h["score"], h["id"]))
        return hits[:max(1, int(limit))]

    def claims_for_dossier(self, dossier_id: int) -> List[Dict[str, Any]]:
        """某档案沉淀过的全部声明指纹（id 升序；shingles 已还原为 list[int]）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, dossier_id, normalized, shingles, label, created_at"
                " FROM claim_fingerprints WHERE dossier_id = ? ORDER BY id",
                (int(dossier_id),)).fetchall()
        out = []
        for r in rows:
            stored = _load(r["shingles"], [])
            out.append({"id": int(r["id"]), "dossier_id": int(r["dossier_id"]),
                        "normalized": str(r["normalized"] or ""),
                        "shingles": stored if isinstance(stored, list) else [],
                        "label": str(r["label"] or ""),
                        "created_at": str(r["created_at"] or "")})
        return out

    # ---- 话术特征 marker 行（L4 参谋；表结构见 MIGRATIONS v4） ----

    def record_markers(self, dossier_id: int, scan: dict) -> bool:
        """落一档案的话术特征行（一档案一条，唯一索引幂等）。

        scan 是 patterns.scan_markers 的返回形状：risk_hits/credibility_hits 的内层
        为 {"label": 中文名, "hits": [...], "points": int}，原样 JSON 序列化存
        （与库内其他 payload 同口径）；marker_points/credibility_points 是扫描时
        由纯函数算好的分数，入库只存不算——大模型不参与任何打分。

        返回 True 表示本次插入成功；scan 为空 / 无 risk_hits 键时不插入返回 False；
        已存在（INSERT OR IGNORE 命中唯一索引）返回 False。dossier_id 不存在时
        外键约束自然抛 IntegrityError（调用方兜）。
        """
        if not isinstance(scan, dict) or not scan or "risk_hits" not in scan:
            return False
        try:
            marker_points = int(scan.get("marker_points", 0))
        except (TypeError, ValueError):
            marker_points = 0
        try:
            credibility_points = int(scan.get("credibility_points", 0))
        except (TypeError, ValueError):
            credibility_points = 0
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO dossier_markers (dossier_id, risk_hits,"
                " credibility_hits, marker_points, credibility_points, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (int(dossier_id), _dump(scan.get("risk_hits") or {}),
                 _dump(scan.get("credibility_hits") or {}),
                 marker_points, credibility_points, _now()))
            return cur.rowcount > 0
