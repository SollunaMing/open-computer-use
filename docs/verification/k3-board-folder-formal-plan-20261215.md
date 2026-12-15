# K3DEB1-1 书签文件夹正式试次计划

批次 `k3-public-json-offline-v1-20261214`，冻结任务 `folder`。使用原生 Wayland 候选 `k3-rv64-native-bookmark-folder-ab1351b1` 和本地模型 `qwen2.5:0.5b`。模型从已核验的菜单动作中选择，夹具仅通过 MCP 执行受限操作。模型回复后须重新核验同一菜单；不得回退到固定选择。[真实模型预检](k3-board-bookmark-controls-preflight-20261215.md)不占正式槽位。

| 槽位 | 运行 ID | 板端结果目录名 |
| --- | --- | --- |
| 1 | `folder-model-170-1` | `bookmark-folder-formal-170-1` |
| 2 | `folder-model-170-2` | `bookmark-folder-formal-170-2` |
| 3 | `folder-model-170-3` | `bookmark-folder-formal-170-3` |

每槽位使用新的实际 SDDM 登录会话、合成工作区和 Chromium 配置。每次启动前先核验原桌面并启动独立回退，回退后核验原会话、选择器、配置归档、服务和试验进程清理。每个正式槽位仅启动一次，失败照录。判定通过必须同时满足原冻结判分器通过、真实模型选中该动作并记录耗时、完成正常 Chromium 退出，以及独立审计完整且错投、无关截图均为零。

| 组件 | 固定 SHA-256 |
| --- | --- |
| labwc | `f69254599b652004eb17b6bfc263332b94c0c3ae2aee6127f301a05a17105b0b` |
| OCU | `ab1351b1af103e3b2d3fb9ccbc56ee2ea2158450dd60f3cee25a9c7d6a29b46e` |
| 探针 | `1eea0c538d87dc8e5233786d87c8f7c1651f5b7bd787264cb363c40ff3f37ba4` |
| 文件夹夹具 | `744abaa663f06b82cb302c4c33707ce7b4fb6f6f5f373ad0ffd044f149a33666` |
| 模型策略 | `7862b3b15c195aa64e73b5de675ee4c543baa9003b4502b6ba9b5782226faac2` |
| 模型中继 | `784dd2219f178e7f58ad67d4b5cc00b0b046597161140db803ef2f6638d6404f` |
| 冻结判分入口 | `f92fec21f6e23961b7e8ddaee4bd4e07bf79716f34f0f2b67e3284a741d89aa2` |
