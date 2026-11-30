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
后续边界为纠删码、跨节点拓扑、在线写入屏障、预测退役、SLA、
分层校验、加密卷密文校验及硬件错误归因。
