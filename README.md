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

## 编码分片重建

没有可信整块副本时，可用编码分片重建原块：数据片逐字节异或编码，
原块为 k 个数据片按下标连接。先登记代际绑定的编码清单（k≤4、≤8 行、
≤2 个故障域、每片≤32 字节，含各行 0/1 系数、预期分片 SHA256 与原块
SHA256），节点再按行登记 hex 分片与传输成本；卷代、块号、编码行或
字节摘要不符的分片一律不可信。同一编码行换 ID 重报不增加秩，不同域的
同系数行各自保留，独立性只看系数不看字节。

选源按传输成本求最小可行集合：`protection=none` 只要求系数行满秩 k；
`protection=domain` 要求删除任一故障域后剩余行仍满秩，便宜基不会被
贴上保护标志。工单记录所用分片、保护承诺与卷代；复验时对仍可信的已选
分片实际做 GF(2) 消元，恢复 k 片原顺序并核对整块 SHA256，通过才把该代
该块标记为可读。证据不足时工单停在等待，旧损坏证据与原字节记录保留；
域撤回后可用行集合随之改变，旧工单不能为新卷代发放可读资格。

```bash
python -m volume_scrub coded-manifest --fixture fixtures/coded-manifest.json --db demo.sqlite
python -m volume_scrub fragment --fixture fixtures/coded-fragment-a.json --db demo.sqlite
python -m volume_scrub coded-repair --fixture fixtures/coded-repair.json --db demo.sqlite
python -m volume_scrub domain --fixture fixtures/coded-domain.json --db demo.sqlite
python -m volume_scrub coded-verify --fixture fixtures/coded-verify.json --db demo.sqlite
```

后续边界为跨节点拓扑、在线写入屏障、预测退役、SLA、
分层校验、加密卷密文校验及硬件错误归因。
