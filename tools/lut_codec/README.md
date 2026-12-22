# LUMIX S1 离线 LUT 工具

从 worktree 根目录运行。编译器依赖 NumPy，像素校验另需 Pillow，测试另需 pytest。

## 编译与解包

```sh
python -B tools/lut_codec/lut_compiler.py --input look.cube --output-dir out
python -B tools/lut_codec/lut_compiler.py --input look.vlt --grid-size 17 --output out/look.binlut
python -B tools/lut_codec/lut_compiler.py --preset swap_rb --grid-size 33 \
  --pixel-fmt 1 --axis-order B-fastest --row-alignment 128 --output out/swap.binlut
```

- CLI 默认同时生成 17³、33³ 两个包。`resample_trilinear(lut, grid_size)` 可在任意整数边长（≥2）的均匀 `[0, 1]` 网格上重采样。`compile_binlut` 采用 [wire v1 约定](../../contracts/lut_wire_v1.h) 中的 17³ 和 33³。
- `.cube` 支持独立 3D LUT、逐通道 `DOMAIN_MIN` / `DOMAIN_MAX` 和 Resolve 的 `LUT_3D_INPUT_RANGE`。超出源输入域时取最近边界；输出到无符号整数时裁到 `[0, 1]` 并四舍五入。`.vlt` 支持 9³ 和 17³ 的 12-bit 整数数据，17³ 节点为 `0, 256, …, 3840, 4095`。两种输入均按 R 最快读取。[Adobe CUBE 规范](https://kono.phpage.fr/images/a/a1/Adobe-cube-lut-specification-1.0.pdf) · [Panasonic VLT Rev.1.0](https://content.connect.panasonic.com/jp-ja/fai/file/73778#page=3)
- 合成表支持 `identity`、`swap_rb` 和 `mono_cyan`。`mono_cyan` 输出 `(0, Y, Y)`，`Y = 0.2126R + 0.7152G + 0.0722B`。
- 32 字节头部为小端，`payload_size` 和 IEEE CRC32 覆盖整个载荷及行填充。`--flags` 默认 0，可按协议组合 `ENABLE=1`、`COMMIT_NOW=2`、`BYPASS=4`。
- 载荷中每点始终按 RGB 放置。`pixel_fmt=0` 使用三个小端 16-bit 字，低 12 位存值。`pixel_fmt=1` 使用一个小端 32-bit 字，R/G/B 分别位于 `[9:0]`、`[19:10]`、`[29:20]`。`pixel_fmt=2` 使用三个小端 16-bit 字。未使用位补零。
- 每行沿最快轴连续存储，G 次之，另一轴最慢。`--row-alignment` 指定每行的字节数向上取整到该值的倍数，默认 1，补零。头部没有记录轴序或对齐量。调用 `deserialize_binlut(blob, axis_order=..., row_alignment=...)` 时应传入编译用值。该函数校验头、长度、CRC 和填充，返回头与 `[B, G, R, 通道]` 排列的整数 RGB 数组。

## 像素验收

```sh
python -B tools/lut_codec/pixel_verifier.py --baseline reference.png --processed identity.png \
  --mode identity --report identity.json
python -B tools/lut_codec/pixel_verifier.py --baseline frames-base --processed frames-swap \
  --mode swap_rb --roi-json chart.json --report swap.json
```

输入可以是两个样张或两个视频抽帧目录。目录中的图片按文件名排序后逐一配对，帧数和对应图像尺寸须相同。支持 JPEG、PNG、TIFF、BMP 和 PPM。无头、逐行紧密排列的 RGB24 使用 `.raw`、`.rgb` 或 `.rgb24` 后缀，并传入 `--raw-size WIDTH HEIGHT`。测量使用应用 EXIF 方向后的 8-bit RGB 值。

ROI JSON 将名称映射到 `[x, y, width, height]`，坐标以定向后图像的左上角为原点。例如 `{"red": [12, 24, 32, 32], "blue": [92, 24, 32, 32]}`。

- `identity` 检查每帧每个 ROI 的各通道均值绝对偏差均严格小于 `2.0`。省略 ROI 时检查整图。
- `swap_rb` 检查 `red` 和 `blue` 两块。基准色的主通道以及处理后翻转到的主通道均须领先另外两个通道至少 `20.0`。省略 ROI 时按相同阈值从基准帧选取红、蓝像素，再检查处理帧中的相同坐标。
- JSON 沿用 `research/probes/s1_verify_repo.py tests --json` 的 `status`、`suites` 和 `totals` 字段。`suites[0].checks` 保存帧路径、ROI、样本数、均值与判定。`PASS`、`FAIL`、`ERROR` 对应退出码 `0`、`1`、`2`。省略 `--report` 时写到标准输出。

## 局部测试

```sh
python -B -m pytest -q -p no:cacheprovider tools/lut_codec
```
