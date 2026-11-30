# 持久卷块校验与局部修复台

离线 SQLite 模拟器；登记卷和校验清单、观测损坏块、登记健康副本、
生成局部修复工单并复验。未校验和受损的区段不会被报告为可读。

```bash
python -m volume_scrub register --fixture fixtures/register-normal.json --db demo.sqlite
python -m volume_scrub scrub --fixture fixtures/scrub-normal.json --db demo.sqlite
python -m volume_scrub replica --fixture fixtures/replica-normal.json --db demo.sqlite
python -m volume_scrub repair --fixture fixtures/repair-normal.json --db demo.sqlite
python -m volume_scrub verify --fixture fixtures/verify-normal.json --db demo.sqlite
python -m unittest discover -s tests -v
```

事件 ID 提供同载荷幂等；证据和决策留在 SQLite，便于回读。

## 预算内观察分支修复策略

`policy-plan` 接收决策树、每块成本、预算、服务窗口与最多四个已批准情景，
模拟每个情景下的真实动作序列，返回保证恢复价值（各情景最小值）、最好恢复
价值（最大值）以及全部可行树的 Pareto 前沿；`policy-next` 只按当前可读块、
剩余预算和已观察复验结果选择下一次尝试，失败同样扣预算；`policy-observe`
消费属于本策略实际工单、已落库的 verify 回执，不接收情景标签，真实结果不
落入任何批准情景时策略停在 `scenario_uncovered`，不再宣称原保证。回执重放
不重复扣预算；卷代变更使策略与已恢复窗口同时失效。`windows` 查询服务窗口
的真实开闭：窗口内所有块都由当前卷代的有效证据（健康校验或未被新损坏压过
的 verified 修复）支持时才计值，prepared/failed 修复不计可读。

后续边界为纠删码、跨节点拓扑、在线写入屏障、预测退役、SLA、
分层校验、加密卷密文校验及硬件错误归因。
