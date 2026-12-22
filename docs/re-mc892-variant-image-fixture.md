# MC892 变体镜像夹具：启动期到底校验什么

2026-12-04。基线 `cb388f5`。零售 NAND 夹具的每个明文部件都能按字节替换后重建（[变体构建器](../qemu/mk_mc892_variant.py)），本页记录八组实测，以及一次**已更正的误测**。

## 结论

**启动只做局部 CRC 自检，不验签。** CRC32 包装例程在零售冷启动里被调用 3 次，分别扫描 1,024、1,024、131,068 B；把该例程入口换成 `udf` 会直接把启动打断在 S3/S4 之前。但把签名算法名、升级公钥坐标改坏，或把验签调用点换成 `udf`，启动毫无反应。

两句话合起来：**被 CRC 覆盖的那约 133 KB 改不得，正文其余 14.8 MB 和整个签名体系在启动路径上没人看。**

## 一个重要更正

本页第一版把 `program +0x587938`、`program +0x4616A2` 当成部件内偏移直接打补丁，这两处实际是**客体虚拟地址**（边界：`VA − 0x130000 = 部件偏移`）。也就是说 V3/V4/V5 三组打在 `VA+0x130000` 上，测的不是目标函数。发现后按正确偏移重做了 V6/V7，结论与第一版相反，本页以 V6/V7 为准。`+0xC73884`（算法名）与 `+0xB4E4BA`（公钥坐标）经复核确实是部件内偏移，V1/V2 有效。

## 夹具机制

```sh
py=/home/user/github-project/lumix/s1/.venv/bin/python
qemu=/home/user/github-project/lumix/s1/build/mc892-stock-combined/obj/qemu-system-arm
out=/home/user/github-project/lumix/s1/build/e2e-logs/mc892-variant-manual-20261204-022022

# 补丁偏移是部件内偏移；VA 换算：offset = VA - 0x130000
"$py" -B qemu/mk_mc892_variant.py -o "$out/v6.img" --patch program:0x457938:fede

# 变体镜像必须同时给出它自己的摘要
"$py" -B qemu/observe_mc892_boot.py --qemu "$qemu" --nand "$out/v6.img" \
  --nand-sha "$(sha256sum "$out/v6.img" | cut -d' ' -f1)" \
  --seconds 60 --collect-runtime-state --out "$out/run-v6"
```

`observe_mc892_boot.py` 默认仍钉死原厂摘要 `3ab2d9b2…f1fa414`，`--nand-sha` 只给变体夹具用。

## 八组结果

| 组 | 目标 | 改动 | S1–S4 | 耗时 |
|---|---|---|---|---|
| V0 | — | 无改动对照，摘要 `3ab2d9b2f8d18ec9` | 全过 | 14.812 s |
| V1 | 算法名（部件 `0xC73884`） | `ecdsa-p256` → `xcdsa-p256` | 全过 | 15.260 s |
| V2 | 升级公钥坐标（部件 `0xB4E4BA`） | 首字节 `d4` → `ff` | 全过 | 15.101 s |
| V3 | 误测（打在 `VA 0x6B7938`） | 首字节 `38`→`3a` | 全过 | 14.938 s |
| V4 | 误测（同上，`udf`） | `ud` 陷阱 | 全过 | 15.105 s |
| V5 | 误测（打在 `VA 0x5916A2`） | `udf` 陷阱 | 全过 | 15.017 s |
| **V6** | **CRC32 例程入口（部件 `0x457938` = VA `0x587938`）** | `udf #0xFE` | **S1/S2 过，S3/S4 `NOT_VERIFIED`，61.7 s** | 被打断 |
| **V7** | **验签调用点（部件 `0x3316A2` = VA `0x4616A2`）** | `udf #0xFE` | 全过 | 15.312 s |

V0 摘要与既有夹具逐字节相同，说明重建路径无偏差。

## 判读

| 判断 | 依据 | 边界 |
|---|---|---|
| CRC32 例程在启动路径上确实执行 | V6 打断启动；[自检测绘](re-mc892-boot-selfcheck-timing.md) 实跑数到 3 次调用、1,024 / 1,024 / 131,068 B | 只覆盖这三块，未见整段 90,225,664 B 扫描 |
| 启动不验签 | V1 改坏算法名、V2 改坏公钥、V7 陷阱验签调用点，三组都正常启动 | 只证明启动路径；升级器/菜单/服务模式未测 |
| 正文改动默认不可见 | V1/V2 的补丁落在 CRC 三块之外，启动无反应 | 若补丁落进被覆盖的 133 KB，预期会被发现（本轮未构造该对照） |

## 复查要点

- 看 `run-*/summary.json` 的 `status` 与 S1–S4 字段，以及 `events.jsonl` 有无 abort。
- 变体只用于仓外实验；原厂 `firmware/S1___V24.zip` 与 `nand.img` 全程只读，运行前后摘要不变。
- `mk_mc892_variant.py` 拒绝把输出写进仓库。
