<!-- ahac:begin -->
## ahac 自我迭代 harness

- 工作目标与红线：`.harness/goal.md`；台账、经验与脚本均在 `.harness/`。
- 仅在**用户主动触发** `/ahac`（setup / evolve / experience / issue / report / revert / uninstall）时执行回顾与沉淀；平时开发不自动跑回顾、不打扰正常任务。
- 观测 hook 只向 `.harness/ledger/sessions.jsonl` 追加聚合计数，失败静默、不联网、不记录文件内容与密钥。
- 改进必须带证据与快照，可用 `python .harness/scripts/ahac.py revert <imp_id>` 回滚。
- 待办跟踪放 `plans/`（进展行带 `YYYY-MM-DD HH:MM:SS` 时间戳），过程文档放 `docs/`。
<!-- ahac:end -->
