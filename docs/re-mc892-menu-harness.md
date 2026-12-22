# MC892 A2 按键与抓帧

在已启动 QMP 的 MC892 8.2.2 板模上使用三种按键别名。上一页和下一页对应实体方向键。分页由固件里的当前页面决定。

| 别名 | 实体控制 | ADC bank / ch | 按下 / 释放 |
|---|---|---|---:|
| `menu-set` | MENU/SET | 1 / 20 | 387 / 700 |
| `previous-page` | UP | 2 / 27 | 387 / 900 |
| `next-page` | DOWN | 2 / 27 | 184 / 900 |

```sh
python -B qemu/mc892_screen.py --socket "$qmp" key menu-set down
sleep 0.6
python -B qemu/mc892_screen.py --socket "$qmp" key menu-set up
```

Python 可用 `qemu.mc892_menu_harness.set_key(qmp, "menu-set", True)` 按下，传 `False` 释放。该接口以及 CLI 的底层 QMP 请求都调用设备已有的 `set_adc_sample`。

```json
{"execute":"qom-set","arguments":{"path":"/machine/mc892-sd-input","property":"set_adc_sample","value":{"bank":1,"ch":20,"value":387}}}
```

原厂扫描调用 `0x2E2844 → 0x27660C` 发起 ADC 转换，轮询并读取结果，经去抖、键位映射和 `0x124001` 发布到 Q274。这三个 ADC 按键的现有设备模型使用轮询转换。读属性 `adc_input_state` 可看到每个已驱动通道的 `sample_updates` 和 `injected_conversions` 累计值。后者只在客体对该通道发起转换时增加。两个方向键使用同一通道，按下和释放应依次完成。首次注入前可先对 MENU/SET 和任一方向键各送一次释放，留出扫描时间使键梯回到中性值，再开始按键序列。

```sh
python -B -m qemu.mc892_menu_harness --socket "$qmp" --repeat boot.png > boot.json
read -r r g b < <(jq -r '.background_rgb | join(" ")' boot.json)
python -B -m qemu.mc892_menu_harness --socket "$qmp" --repeat \
  --background "$r" "$g" "$b" later.png > later.json
```

`capture_frame(qmp, path, background=None, *, threshold=8, fmt="rgba", repeat=False)` 在暂停期间读取自动识别的 R5-F 活动源和元数据，随后恢复原先运行的 VM。启用 `--repeat` 会在同一次暂停内分别读取两次，再独立编码并比对 PNG 的 SHA-256。JSON 记录原始像素解释、RGB8 PNG、宽高、虚拟纳秒和板模场序。帧号为自动面板时钟完成的场对数，开机前为 0。它用于给取样定位，图像内容比较以像素摘要为准。

首张图以 RGB 众数为底色。并列时取 RGB 字典序首色。后续捕获沿用该颜色，以三个通道的最大绝对差严格大于阈值为非底色像素，比例分母为该图全部像素。默认阈值为 8。按键需显式调用。抓帧通过 OSD 只读来宾活动源并在宿主写文件。 [输入和显示接线](re-mc892-osd-sd-input.md)

## A1 通过后的 A2 验收

用同一构建启动固定 NAND。等 A1 通过后，从仓库根目录执行以下命令。将 `qmp` 设为该运行的 QMP socket 路径，将 `out` 设为尚未创建的输出目录。以下命令复用启动黑屏的 RGB 底色 `0 0 0`。

```sh
bash -eu -s -- "$qmp" "$out" <<'SH'
qmp=$1
out=$2
py=${PYTHON:-python3}
mkdir "$out"
key() {
    "$py" -B qemu/mc892_screen.py --socket "$qmp" key "$1" "$2"
}
capture() {
    "$py" -B -m qemu.mc892_menu_harness --socket "$qmp" --repeat \
        --background 0 0 0 "$out/$1.png" > "$out/$1.json"
}
key menu-set up
key previous-page up
sleep 0.6
capture before
for name in menu-set next-page previous-page; do
    key "$name" down
    sleep 0.6
    key "$name" up
    sleep 0.8
    capture "$name"
done
SH
```

核对 `menu-set.png` 是否显示原厂主菜单，确认 `next-page.png` 翻页及 `previous-page.png` 返回原页。对应 JSON 记录每张图的宽高、非底色像素数、占比和同帧重复导出摘要。主菜单帧当前为 `NOT_RUN`。按键到原厂中断的因果链仍为 `UNVERIFIED`。
