# K3DEB1-1 导出正式试次计划

活动 `k3-public-json-offline-v1-20261214`，冻结任务 `export`。预检 `157` 不计入。使用同一个原生 Wayland 候选 `k3-rv64-native-preview-pruned-b01e6b44` 和本地模型 `qwen2.5:0.5b`。模型选择已观测的格式标签；其余动作由受限 MCP 夹具执行。模型回复后必须重新核对同一弹出面的像素，不能回退到固定选择。

| 槽位 | 运行 ID | 板端结果目录名 |
| --- | --- | --- |
| 1 | `export-model-158-1` | `export-native-formal-158-1` |
| 2 | `export-model-158-2` | `export-native-formal-158-2` |
| 3 | `export-model-158-3` | `export-native-formal-158-3` |

每槽位独立的实际 SDDM 登录会话、工作区和浏览器配置。开跑前核验原桌面并启动独立回退。每槽位启动一次；保留失败，不以产物复核替换运行结果。使用冻结判分器验证源工作簿、HTML 表格与 Chromium 最后访问记录。正式通过还要求完整审计、零错投及无关截图、真实模型耗时、正常关闭 Calc 和 Chromium、原工作簿字节不变。

固定 SHA-256：

| 组件 | 摘要 |
| --- | --- |
| labwc | `f69254599b652004eb17b6bfc263332b94c0c3ae2aee6127f301a05a17105b0b` |
| OCU | `b01e6b448e0b1100d8d26d3dd399569b0da0da6692787afc50b5b97d29cf4f2f` |
| 探针 | `1af0a6db85e05e81d5a942821c4c5c504a7258771e97c8c3511e2256527843f6` |
| 导出夹具 | `3e14e6c98fcbff6317f153eb508feebf786b27d334e4e19481e00129f41e89bd` |
| 模型中继 | `1cc9018460e9486169a86b01ad8258b99a2fff57c91b332cae9b138e926849ee` |
| 模型策略 | `3fd71082061ba22fa0e37f25ddf2db304ce10d8425a56503343c795eb2edd611` |
| 冻结入口 | `f92fec21f6e23961b7e8ddaee4bd4e07bf79716f34f0f2b67e3284a741d89aa2` |
| 冻结 Calc 判分 | `ecd183950a159ae78f53a56e9eef8936fffbb2aa05e3c5c28f32ecb9a6dc6f9a` |
