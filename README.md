# 本地协作字幕编辑器

一套无第三方依赖的本地双目录协作编辑器。馆内目录同时保存公开台词与私有旁注；合作社目录和交换包只包含经过白名单导出的公开数据。

## 选定的撤销权方案

采用题目中的第二种方案：

> **交付时给合作社分出一条自主的公开编辑史。**

具体权限是：

- 合作社端可以在断线时编辑、`undo`、`redo` **本人的公开操作**，这些操作有独立的 `PUB-C-####` 编号。
- 已交付公开分支的撤回权归合作社分支：它可用 `withdraw-delivered` 追加一笔新的合作社公开撤回；历史不会被馆内远程抹掉。
- 馆内对**尚未交付**的混合笔可以整笔撤销，公开字句和私有旁注在一次本地裁定中一起回退。
- 混合笔的公开半笔一旦交付并确认，馆内不能再把整笔事务从共同历史中抹除。馆内撤混合笔时：
  - 私有半笔在馆内撤销；
  - 同时生成一笔**新的、独立编号的公开订正提案**；
  - 该提案回到合作社端，按最后确认的共同公开底稿做三方合并。
- 合并始终只看公开锚点和公开字符区间，不读取、不导出私有旁注或其全文偏移。

这保留了合作社离线撤销/重做的确定性；代价是馆内已交付混合笔不再有跨边界的原子整笔撤销，只能做公开订正。

## 一键验证

```bash
bash ./demo.sh
```

它会运行：

1. 11 个单元测试；
2. 37 项内置端到端断言，生成在 `demo-run/`；
3. 独立进程的 CLI 场景，生成在 `cli-run/`。

只运行内置场景：

```bash
python3 -m collab_editor demo --root ./demo-run
cat ./demo-run/DEMO-REPORT.md
```

只运行两条同文句的真实 CLI 流程：

```bash
bash examples/scenario.sh ./cli-run
```

## 目录与信任边界

```text
museum/
  collab.json
  doc.json                 # 公开锚点和公开文本
  history.json             # 公开史
  public.txt               # 可发出的公开稿
  outbox/                  # 白名单公开包
  reports/                 # 公开合并答复
  conflicts/               # 公开冲突单
  private/                 # 0700
    private.json           # 旁注、全文位置、内部 MX/PV 序号和混合事务映射

coop/
  collab.json
  doc.json
  history.json             # 交付后自主的公开史
  stacks.json              # 本人 undo/redo 栈，只含公开 span
  undo-policy.json
  outbox/ reports/ conflicts/

exchange/
  *.json                   # 双方实际交换的公开包/答复
```

真正不能给对方读的是 `museum/private/`。合作社目录、`exchange/`、馆内 `outbox/`、公开报告和冲突单都可接受隐私扫描：

```bash
python3 -m collab_editor audit \
  --external ./cli-run/coop \
  --external ./cli-run/exchange \
  --external ./cli-run/museum/outbox \
  --canary '你的私有旁注特征串'
```

## 两条同文句的操作方式

初始化时给两句相同文字分配不同的稳定公开锚点，例如 `A1`、`A2`。因此“改第二句”不会因为字符串相同而误中第一句；私有旁注挂在 `A1` 上，也不会用会漂移的绝对全文偏移去改写公开稿。

```bash
./collab init --root /tmp/page/museum --role museum --author museum \
  --anchor 'A1=潮水退回桥下。' \
  --anchor 'A2=潮水退回桥下。'

./collab deliver --from /tmp/page/museum --to /tmp/page/coop \
  --packet /tmp/exchange/delivery.json

./collab edit --root /tmp/page/coop --anchor A2 \
  --old '潮水退回桥下。' --text '潮水漫过桥下。'
./collab undo --root /tmp/page/coop
./collab redo --root /tmp/page/coop
./collab push --root /tmp/page/coop --out /tmp/exchange/coop.json

./collab note --root /tmp/page/museum --anchor A1 \
  --text '私有双关考证，不能出门'
./collab merge --root /tmp/page/museum \
  --packet /tmp/exchange/coop.json \
  --answer-out /tmp/exchange/answer.json
```

合并答复中的 `affected_locations` 只包含公开锚点和锚点内字符位置，例如：

```json
{
  "anchor": "A2",
  "base_start": 2,
  "base_end": 4,
  "before": "退回",
  "after": "漫过"
}
```

随后馆内可在旁注所属的同一公开锚点 `A1` 改一个字：

```bash
./collab edit --root /tmp/page/museum --anchor A1 \
  --old '潮水退回桥下。' --text '潮光退回桥下。'
./collab push --root /tmp/page/museum --peer coop \
  --out /tmp/exchange/museum.json
./collab merge --root /tmp/page/coop --packet /tmp/exchange/museum.json
```

该答复只会指出 `A1` 的一处公开 hunk；私有注不会变成第二个位置，也不会制造公共冲突。

## 同一行被双方各自切开

初始公开锚点 `L1 = 一二三四五六七八`，双方离线分别在第 2、5 个字符处插入换行：

```text
共同底稿：一二三四五六七八
馆内切点：一二 / 三四五六七八
合作切点：一二三四五 / 六七八
合并结果：一二
          三四五
          六七八
```

合并器以最后确认的共同公开底稿为 base 做三方 span 合并。不同偏移的切点会同时保留；完全相同的切点和相同插入会幂等合并；同一点插入不同文本或重叠替换会生成一张公开冲突单，指出唯一的锚点和字符区间。

冲突单位于 `conflicts/CF-####.json` 和 `.txt`，可选择：

```bash
./collab resolve --root <workspace> --conflict CF-0001 --choice ours
./collab resolve --root <workspace> --conflict CF-0001 --choice theirs
```

## 混合修改

```python
from collab_editor import Workspace

museum = Workspace("./museum")
result = museum.mixed_edit(
    "A1",
    "新的公开句子",
    "新的私有旁注或对原旁注的修订",
    old="旧的公开句子",
    note_id="NT-0001",       # 可选：修订既有旁注
)

# 未交付：整笔撤销。
museum.undo_mixed(result["internal_id"])
```

若公开半笔已经交付并确认，再次调用 `undo_mixed` 会返回：

```json
{
  "policy": "public-correction-proposed",
  "public_correction": {
    "kind": "correction",
    "corrects": "PUB-M-0001"
  }
}
```

外部包经过 `privacy.public_op_view()` 白名单构造，不会复制内部对象，因此不会带出：

- `MX-####` / `PV-####` 内部编号；
- 旁注正文或 `annotations` 字段；
- `full_text_start` / `full_text_end`；
- `internal_seq`、纯私有操作次数或私有计数；
- 馆内混合事务到公开操作的映射。

公开编号只数公开变化；纯私有注不占用、不断开公开编号。

## 主要模块

- `collab_editor/document.py`：稳定锚点公开文档和 span 编辑。
- `collab_editor/merge.py`：只依赖公开 base/local/remote 的三方合并。
- `collab_editor/workspace.py`：目录存储、undo/redo、交付、包、确认、冲突和混合事务策略。
- `collab_editor/privacy.py`：白名单导出与泄漏扫描。
- `collab_editor/demo.py`：题目场景的可执行断言。
- `tests/test_collab_editor.py`：回归测试。

## 非目标

这是本地文件协作原型，不提供实时 CRDT 协同、服务端鉴权或恶意同机用户隔离。若要把目录边界变成操作系统级保密边界，应以另一个低权限用户运行合作社端，只通过权限受限的 `exchange/` 交换包，并且不要共享整个馆内目录。

## 教案化名服务（`collab_editor/aliases/`）

在已有“对外送稿 + 场馆实收凭据”的字幕台之外，加一套**教案化名服务**。它只从“已被指定场馆真实收下”的字幕版认领发言位置，位置用合稿后仍可查的稳定公开锚点（如 `A1#p2`）携带；真名、内柜合成编号一律不出柜。

### 选定方案：逐展封存化名分配册

题目给了两条路，这里选第一种并做好：

- **逐展建立并封存化名分配册**（本实现）：每个展览范围一本只追加、SHA-256 哈希链相扣、可分卷封存的册子，落的是“实际使用值”。
- 另一条“范围专用密钥 + 内部编号生成候选号”更适合大量报名展尚未成案的情形；本场景存在“馆方保留化名 M、只许占一个代号、旧签不得改派”这类对**已封存实际值**的约束，分配册天然贴合，故不采用候选派生。

### 信任边界与角色

| 组件 | 持有 | 边界 |
| --- | --- | --- |
| 字幕台 `Receipt` | 席号（甲站/X、乙站/Y）、合稿位置、实收版本 | 对外凭据，无真名 |
| 内柜 `InnerCabinet` | 真名、合成编号、席号归属、各席凭据的对照许可 | 最高密级，只在柜内参与判断 |
| 分配册 `AllocationLedger` | 每范围代号→归属人的只追加占用记录、批次状态 | 按范围隔离，互不相通 |
| 展票 `PublicTicket` | 范围展示名、范围本地代号、位置、随机票号、范围密钥 HMAC | 唯一可出柜制品 |

核心规则的落点：

- **跨席并号**：来自不同字幕席的两组编号，只有两边说者凭据都许可该展览对照，且内柜确认为同一人，才在该范围给同一化名（`InnerCabinet.can_share_alias`）。
- **未许可联查的两个范围各出不相通代号**：每范围独立册子、独立派生根密钥、独立随机票号。
- **不得并号/改派**：代号一旦在某范围归属某人即永久占用；他人再要同号直接结构性拒绝，已签批次不可撤回、不可改派（`LedgerError`）。
- **整场裁定**：借展方按不可变动的在用化名、每人代号上限 `reserved_per_speaker`、本批占用上限 `batch_cap` 核一整场；任一条不过整场拒签且不落册，绝不把两位说者并成一位。
- **事后复算**：`recompute()` 对已签旧版或待签版重放裁定，不改动封存记录；待签版可 `withdraw()` 释放预留。
- **并发订号与预留**：服务以单锁串行化，同批并发申请去重为一次占用；开幕前可 `reserve_opening()` 预留用量。
- **换届留卷**：`rotate_volume()` 封存当前卷并开新卷，哈希链跨卷相接，老卷保留可逐卷 `verify_chain()` 验真；密钥轮换与历史核验分别留卷。
- **跨展不可关联**：代号是**范围本地命名空间**，别馆目录字面撞同一个字（如都叫 `M`）合法且不构成对应；真正全局唯一、不可复现的是随机票号，`UnlinkabilityAuditor` 盯票号跨展重复与内柜敏感标记（`IC-` 等）。展票不承诺消除公开讲话内容（声线、措辞）自带的线索。

### 题面场景的可执行结论

馆甲实收版含甲站 X、乙站 Y，内柜确认同一人且两方均准春展对照，馆甲保留化名 M 且本批只许一个代号 → v1 可签，两席并到一张 M 票；后段换成另一位主持人须占第二个号，撞本批上限，v2 整场拒签且不留占用；把 M 的封存许可改派给另一位独立说者，被只追加册子拒绝；春展/秋展两范围的对外票无任何共同指认字段。

### 验证

```bash
python3 -m unittest tests.test_aliases -v   # 22 个化名服务单测
python3 -m collab_editor alias-demo --root ./alias-demo-run
cat ./alias-demo-run/ALIAS-REPORT.md        # 23 项场景断言
```

`bash ./demo.sh` 会一并运行上述单测与场景（合计 33 个单测）。

模块：`aliases/models.py`（凭据与范围）、`cabinet.py`（内柜）、`ledger.py`（封存分配册）、`service.py`（整场裁定/并发/复算）、`ticket.py`（展票、范围密钥、不可关联审计）、`demo.py`（场景断言）。
