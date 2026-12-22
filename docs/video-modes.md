# 初代 DC-S1 拍摄模式表

每行是一个有原厂来源的模式族，状态为 `OFFICIAL`，本项目机身验证为 `NOT_RUN`。这是模式查询工具的原始数据。固件“基础”指对应地区原始手册的功能。北美出厂 NTSC 机身从 1.5 起可选 PAL 的 50p/25p。欧洲 DCS1E 手册在基础模式及 1.2 MOV 表中均列出 50/25p，查询时用 --region EU。欧洲的 --system 仅筛选帧率族。表内数字为菜单标称帧率，29.97/59.94 等实际时基见对应规格，采集与成片帧率分别列出。路径 card 指内录，hdmi 指常规视频输出，ninja 和 assist 指外录 RAW。码率单位为 Mb/s，外录文件的编码和码率由录机设置。右栏数字是松下 PDF 阅读器页码。EU 前缀对应欧洲 DCS1E 说明书，其余为北美版。[北美说明书][manual] · [欧洲说明书][eu] · [各版本发布记录][fw]

| ID | 起始固件 | SFU2 | 路径 | 图像区域 | 分辨率 | 画幅 | 采集 fps | 成片 fps | 采样 | 位深 | Mb/s | 编码或信号 | 选择理由及限制 | PDF 页 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| mp4-4k-fast | 基础 | 否 | card | APS-C | 3840×2160 | 16:9 | 60/50 | 同采集 | 4:2:0 | 8 | 150 | MP4 AVC | 较高时间分辨率，APS-C 视角，LPCM，单次 29分59秒 | 235,239,561,EU235,EU239 |
| mp4-4k | 基础 | 否 | card | FULL/APS-C | 3840×2160 | 16:9 | 30/25/24 | 同采集 | 4:2:0 | 8 | 100 | MP4 AVC | 可选全幅，AAC，适合直接交付 | 235,238,239,561,EU235,EU238,EU239 |
| hlg-4k | 基础 | 否 | card | FULL/APS-C | 3840×2160 | 16:9 | 30/25/24 | 同采集 | 4:2:0 | 10 | 72 | MP4 HEVC | 基础 HLG 10-bit，播放端需支持 HEVC/HLG | 233,235,238,561,EU233,EU235,EU238 |
| mp4-fhd-fast | 基础 | 否 | card | FULL/APS-C/P-P | 1920×1080 | 16:9 | 60/50 | 同采集 | 4:2:0 | 8 | 28 | MP4 AVC | FHD 较高帧率，小于 4K 文件 | 235,238,561,EU235,EU238 |
| mp4-fhd | 基础 | 否 | card | FULL/APS-C/P-P | 1920×1080 | 16:9 | 30/25 | 同采集 | 4:2:0 | 8 | 20 | MP4 AVC | 较低存储预算，AAC | 235,238,561,EU235,EU238 |
| slow-fhd180 | 基础 | 否 | card | FULL缩窄/APS-C | 1920×1080 | 16:9 | 180 | 30 | 4:2:0 | 8 | 20 | MP4 AVC | 约六倍慢放，无声、MF，最长 15 分钟 | 235,238,247,EU235,EU238,EU247 |
| slow-fhd150 | 基础 | 否 | card | FULL/APS-C | 1920×1080 | 16:9 | 150 | 30 | 4:2:0 | 8 | 20 | MP4 AVC | 约五倍慢放，无声、MF | 235,238,247,EU235,EU238,EU247 |
| slow-4k60 | 基础 | 否 | card | APS-C | 3840×2160 | 16:9 | 60 | 30 | 4:2:0 | 8 | 100 | MP4 AVC | 约两倍慢放，无声、MF | 235,239,247,EU235,EU239,EU247 |
| slow-4k48 | 基础 | 否 | card | APS-C | 3840×2160 | 16:9 | 48 | 23.98 | 4:2:0 | 8 | 100 | MP4 AVC | 约两倍慢放，无声、MF | 235,239,247,EU235,EU239,EU247 |
| avchd-60p | 基础 | 否 | card | FULL/APS-C/P-P | 1920×1080 | 16:9 | 60 | 同采集 | 4:2:0 | 8 | 28 | AVCHD AVC | 北美版 AVCHD Progressive，SD 卡，Dolby Audio | 234,238 |
| avchd-50p | 基础 | 否 | card | FULL/APS-C/P-P | 1920×1080 | 16:9 | 50 | 同采集 | 4:2:0 | 8 | 28 | AVCHD AVC | 欧洲版 AVCHD Progressive，SD 卡，Dolby Audio | EU234,EU238 |
| avchd-24p | 基础 | 否 | card | FULL/APS-C/P-P | 1920×1080 | 16:9 | 24 | 同采集 | 4:2:0 | 8 | 24 | AVCHD AVC | SD 卡，Dolby Audio | 234,238,EU234,EU238 |
| slow-eu-fhd150 | 基础 | 否 | card | FULL缩窄/APS-C | 1920×1080 | 16:9 | 150 | 25 | 4:2:0 | 8 | 20 | MP4 AVC | 欧洲表，约六倍慢放，无声、MF | EU235,EU238,EU247 |
| slow-eu-fhd125 | 基础 | 否 | card | FULL/APS-C | 1920×1080 | 16:9 | 125 | 25 | 4:2:0 | 8 | 20 | MP4 AVC | 欧洲表，约五倍慢放，无声、MF | EU235,EU238,EU247 |
| slow-eu-4k50 | 基础 | 否 | card | APS-C | 3840×2160 | 16:9 | 50 | 25 | 4:2:0 | 8 | 100 | MP4 AVC | 欧洲表，约两倍慢放，无声、MF | EU235,EU239,EU247 |
| mov-4k8 | 1.2 | 是 | card | APS-C | 3840×2160 | 16:9 | 60/50 | 同采集 | 4:2:0 | 8 | 150 | MOV AVC | LPCM，高帧率下 8-bit，单次 29分59秒 | 528,529,562,EU528,EU529,EU235 |
| mov-4k422 | 1.2 | 是 | card | FULL/APS-C | 3840×2160 | 16:9 | 30/25/24 | 同采集 | 4:2:2 | 10 | 150 | MOV AVC | 内录 4:2:2 供调色，帧率低于 50p | 528,529,562,576,EU528,EU529,EU235,EU570 |
| mov-fhd422 | 1.2 | 是 | card | FULL/APS-C/P-P | 1920×1080 | 16:9 | 60/50/30/25 | 同采集 | 4:2:2 | 10 | 100 | MOV AVC | FHD 10-bit 与 LPCM | 238,528,562,576,EU238,EU528,EU235,EU570 |
| hdmi-4k422 | 1.2 | 是 | hdmi | APS-C | 3840×2160 | 16:9 | 60/50 | 同采集 | 4:2:2 | 10 | 外录决定 | HDMI YUV | 要求接收端支持，使用此设置时停止卡内录像 | 529,532,560,EU529,EU532,EU235,EU528 |
| mov-6k | 2.0 | 是 | card | FULL | 5952×3968 | 3:2 | 24 | 同采集 | 4:2:0 | 10 | 200 | MOV HEVC | 全幅 3:2、可留上下裁切余量，单次 15 分钟 | 576,577,578,EU570,EU571,EU572 |
| mov-59k | 2.0 | 是 | card | FULL | 5888×3312 | 16:9 | 30/25/24 | 同采集 | 4:2:0 | 10 | 200 | MOV HEVC | 全幅读出、宽屏构图，单次 15 分钟 | 576,577,578,EU570,EU571,EU572 |
| mov-54k | 2.0 | 是 | card | FULL | 5376×3584 | 3:2 | 30/25 | 同采集 | 4:2:0 | 10 | 200 | MOV HEVC | 3:2 画幅可到 30p，单次 15 分钟 | 576,577,578,EU570,EU571,EU572 |
| mov-c4k-fast10 | 2.0 | 是 | card | APS-C | 4096×2160 | 17:9 | 60/50 | 同采集 | 4:2:0 | 10 | 200 | MOV HEVC | C4K 高帧率内录，单次 29分59秒 | 577,578,EU571,EU572 |
| mov-c4k-fast8 | 2.0 | 是 | card | APS-C | 4096×2160 | 17:9 | 60/50 | 同采集 | 4:2:0 | 8 | 150 | MOV AVC | C4K 高帧率、较低码率，单次 29分59秒 | 577,578,EU571,EU572 |
| mov-c4k422 | 2.0 | 是 | card | FULL/APS-C | 4096×2160 | 17:9 | 30/25/24 | 同采集 | 4:2:2 | 10 | 150 | MOV AVC | 可选全幅或 APS-C，内部 4:2:2 | 577,578,EU571,EU572 |
| mov-4k-fast10 | 2.0 | 是 | card | APS-C | 3840×2160 | 16:9 | 60/50 | 同采集 | 4:2:0 | 10 | 200 | MOV HEVC | 普通 UHD 高帧率内录，单次 29分59秒 | 577,578,EU571,EU572 |
| mov-4ka50-10 | 2.0 | 是 | card | APS-C | 3328×2496 | 4:3 | 50 | 同采集 | 4:2:0 | 10 | 200 | MOV HEVC | 变形宽银幕 50p，单次 29分59秒 | 578,579,EU572,EU573 |
| mov-4ka50-8 | 2.0 | 是 | card | APS-C | 3328×2496 | 4:3 | 50 | 同采集 | 4:2:0 | 8 | 150 | MOV AVC | 变形宽银幕 50p、较低码率，单次 29分59秒 | 578,579,EU572,EU573 |
| mov-4ka422 | 2.0 | 是 | card | APS-C | 3328×2496 | 4:3 | 30/25/24 | 同采集 | 4:2:2 | 10 | 150 | MOV AVC | 变形镜头内录、4:2:2，监看可选去挤压 | 577,578,585,EU571,EU572,EU578 |
| ninja-59k | 2.0 | 是 | ninja | FULL | 5888×3312 | 16:9 | 30/25/24 | 同采集 | RAW | 12 | 外录决定 | HDMI RAW → ProRes RAW | NINJA V，机身卡内暂停录像 | 586,588,EU579,EU581 |
| ninja-4k | 2.0 | 是 | ninja | APS-C | 4128×2176 | 17:9 | 60/50/30/25/24 | 同采集 | RAW | 12 | 外录决定 | HDMI RAW → ProRes RAW | NINJA V，注意与 C4K 内录宽度不同 | 586,588,EU579,EU581 |
| ninja-35k | 2.0 | 是 | ninja | APS-C | 3536×2656 | 4:3 | 50/30/25/24 | 同采集 | RAW | 12 | 外录决定 | HDMI RAW → ProRes RAW | NINJA V，变形宽银幕 | 586,588,EU579,EU581 |
| assist-59k | 2.1 | 是 | assist | FULL | 5888×3312 | 16:9 | 30/25/24 | 同采集 | RAW | 12 | 外录决定 | HDMI RAW → Blackmagic RAW | Video Assist 5或7英寸 12G HDR，需兼容录机固件 | 588,601,EU581,EU594 |
| assist-4k | 2.1 | 是 | assist | APS-C | 4128×2176 | 17:9 | 60/50/30/25/24 | 同采集 | RAW | 12 | 外录决定 | HDMI RAW → Blackmagic RAW | Video Assist 12G HDR，与录机确认所选模式 | 588,601,EU581,EU594 |
| assist-35k | 2.1 | 是 | assist | APS-C | 3536×2656 | 4:3 | 50/30/25/24 | 同采集 | RAW | 12 | 外录决定 | HDMI RAW → Blackmagic RAW | Video Assist 12G HDR，变形宽银幕 | 588,601,EU581,EU594 |

FULL / APS-C 表示手册的读出区域，P-P 表示逐像素。APS-C 镜头会限制 FULL。180 fps 会缩窄 FULL 视角，4K 高速视频固定 APS-C。精确水平视角、电子防抖的额外裁切与镜头呼吸要用同一焦距、对焦距离和测试图测量，当前为 `UNKNOWN`。AVCHD/FHD 的隔行选项及其传感器与封装时基另见两份手册 p.234，表中优先收录可直接选择的内录与外录工作流。RAW 的“同采集”表示相机输出的时基，最终封装取决于录机。[读出区域 pp.238–239][area] · [HDMI RAW p.588][raw] · [DC-S1 编码规格][spec]

[manual]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf
[area]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=238
[raw]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=588
[fw]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1.html
[spec]: https://help.na.panasonic.com/answers/features-and-specifications-lumix-s-series-model-dc-s1/
[eu]: https://tda.panasonic-europe-service.com/docs/1524932804-6011-C7F19B7195C945BD2DF58F09956583F4563558C9/tsn3/data/ALL/DCS1E/OI/1001495/dvqp1874za.pdf
