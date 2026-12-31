# 价值评估：净价值、置信度与周期复检

`value` 由 `apply`/`verify` 时计算并写入 `improvements.jsonl`；`value list` / `value recheck` / `report` 可随时重算。下文 `ahac value <action>` 即 `python .harness/scripts/ahac.py value <action>`。

## 单项改进价值分

### 1. 信号频次 occ

- 候选显式给 `occ` 则取 `max(1, occ)`；
- 否则若给 `fingerprints`：统计 apply 之前各会话中命中的错误指纹次数，至少 1；
- 否则 `occ = 1`。

### 2. 改善幅度 improvement_ratio（限幅 [-1, 1]）

对绑定 `metric` 的 baseline 值 `base` 与当前值 `cur`（`plan_stall_days` 取 `p50`/`max`/`value` 首个可用）：

- `direction: lower`（越低越好）：`base != 0` 时 `(base - cur) / abs(base)`；
- `direction: higher`（越高越好）：`base != 0` 时 `(cur - base) / abs(base)`；
- `base == 0`：lower 时 `cur <= 0` 记 `1`，`cur > 0` 记 `-1`；higher 时 `cur > 0` 记 `1`，`cur == 0` 记 `0`，`cur < 0` 记 `-1`。

### 3. 收益 benefit

```
benefit = severity_weight × (1 + min(3, log2(1 + occ))) × improvement_ratio
```

`severity_weight` 来自候选 `severity`：`P0=3`、`P1=2`、`P2=1`，缺省 `default=1`。

### 4. 成本 cost

```
cost = context_chars_added / chars_cost_unit
     + files_added × file_cost
     + risk_penalty
```

- `context_chars_added`：候选显式 `context_chars_added` 优先；否则 `max(0, 当前 always_context_chars − context_chars_baseline)`（apply 自动记录改动前常驻字符基线）；否则 0。
- `files_added`：候选显式值，否则 `len(files)`。
- `risk_penalty`：`risk == high` 时为 `high_risk_penalty`（默认 0.5），`low` 为 0。
- 默认参数：`chars_cost_unit=500`、`file_cost=0.25`。

### 5. 净价值 value

```
value = benefit − cost
```

### 6. 置信度 confidence

- `n_sessions`：apply 之后的新会话数（按 `applied_at` 比较；无 `applied_at` 时取记录中 `applied_sessions`/`apply_session_count`）。
- `n_sessions < 2` → `none`（样本不足）；
- `n_sessions >= verify_after_sessions`（默认 4）且 `evidence` 非空且 `metric` 非启发式（启发式集合：`user_correction_rate`）→ `high`；
- 其余（2–3 会话或启发式指标）→ `low`。

### 7. 结论判定（verdict / status）

| 条件 | verdict / status |
|---|---|
| 缺 baseline 值或缺当前指标值 | `no-data`（`value=0`、`confidence=none`） |
| `confidence == none`（<2 会话） | `no-data`（`value=0`） |
| `value <= 0` | `verified-ineffective`（建议回滚） |
| `value > 0` 且 `confidence == high` | `verified-effective` |
| `value > 0` 且 `confidence == low` | `provisional`（后续会话/下一轮复检） |

## CLI

```bash
# 按净价值降序输出改进与经验价值表
ahac value list [--json]
# 周期复检：重算价值，净价值 ≤0 标 stale（追加记录），输出回滚/降级/裁剪建议
ahac value recheck [--json]
```

`list` 汇总 `applied`/`provisional`/`verified-effective`/`verified-ineffective`/`stale` 状态的最新改进，每项带 `benefit`/`cost`/`value`/`confidence`/`verdict`/`metric`/`n_sessions` 等；经验部分按 `exp_value` 降序。

## 周期复检（`ahac value recheck`）

- 对状态为 `applied`/`provisional`/`verified-effective` 的改进重算价值：
  - `verdict != no-data` 且（`verdict == verified-ineffective` 或 `value <= 0`）→ 追加一条 `status: stale` 记录（含 `prev_status`、`value`、`benefit`、`cost`、`confidence`、`verdict`、`reason`、`ts`），不改写旧记录；
  - 其他状态（含 `verified-ineffective`/`stale`/`reverted`/`no-data`）只重算用于展示，不追加。
- 输出字段：
  - `stale`：按 `value` 升序的 stale 列表；`revert_suggestions`：stale 的 id 顺序（价值最低先回滚）；
  - `exp_suggestions`：`status == hot` 或 `weight >= experience_promote` 且 `exp_value <= 0` 的经验，建议降级/归档；
  - `budget`：`{"context_chars": 当前常驻字符, "limit": 预算, "over": 超出字符}`；
  - `trim_suggestions`（常驻预算裁剪顺序）：
    1. 若 hot 经验条数 > `experience_cap`（默认 12）：先按 `exp_value` 从低到高降级超出的经验（`kind: experience-demote`）；
    2. 若 `over > 0`（常驻上下文超 `budgets.context_chars`）：继续按 `exp_value` 升序降级其余 hot 经验（`experience-demote`），再按改进 `value` 升序回滚低价值改进（`kind: improvement-revert`）。
- 持久化：仅 `recheck` 会向 `improvements.jsonl` 追加 stale 记录；`report` 内只读调用（dry-run）不写任何台账。
- 复检后按建议执行 `ahac experience demote` / `ahac revert <id>`（high 风险回滚前向用户确认）。

## 经验净价值

```
resolved_rate = resolved / max(1, lookups)
exp_value     = weight × resolved_rate − promoted_rule_chars / 500
```

- `promoted_rule_chars` 为常驻规则中该经验行字符数（未 promote 为 0，成本≈0）。
- 复检对 `exp_value ≤ 0` 的高权/hot 经验给出降级建议；经验权重/升降级详见 [experience.md](experience.md)。

## harness ROI 口径（只报事实，不编工时）

`ahac report` 的 ROI 章节固定报告：

- **机制成本**：常驻上下文字符数 / 预算（%）；`.harness/` 台账体积（KB、字节、文件数）；观测覆盖会话数 `n_sessions`；`/ahac` 使用次数（`state.iteration`/`generation`/`evolve_count`，缺失时按改进记录数估算并注明）。
- **机制收益**：关键指标（`repeat_error_sessions`、`error_rate`、`retry_rate`、`user_correction_rate`、`manual_step_repeat`、`always_context_chars`）与基线（`state.baseline_metrics`/`baseline`）的对比，无基线时注明「无基线」。
- **改进结论**：`verified-effective` 数 / `reverted` 数 / `verified-ineffective` 数；高权重经验条数（`status=hot` 或 `weight ≥ experience_promote`）。
- **禁止编造**：不报「节省多少小时」等人力换算；不粉饰 `no-data`。

## 可调配置（`.harness/config.json`）

```json
{
  "thresholds": {
    "verify_after_sessions": 4,
    "experience_promote": 3,
    "experience_cap": 12,
    "experience_decay": 0.985,
    "experience_cold_days": 30,
    "experience_rule_chars_cap": 1200,
    "value": {
      "chars_cost_unit": 500,
      "file_cost": 0.25,
      "high_risk_penalty": 0.5,
      "severity_weights": {"P0": 3, "P1": 2, "P2": 1, "default": 1},
      "budgets": {"context_chars": 8000}
    }
  }
}
```

`budgets.context_chars` 也可放在顶层 `budgets.context_chars`（`thresholds.value.budgets` 优先）。缺省或非法值回退内置默认（500 / 0.25 / 0.5 / 3-2-1 / 8000 / 4 条会话）。
