# K3DEB1-1 普通书签正式试次计划

批次 `k3-public-json-offline-v1-20261214`，任务 `bookmark`。使用 `k3-rv64-native-bookmark-page-4d2398a8` 和本地模型 `qwen2.5:0.5b`。模型从已核验的管理器菜单动作中选择，返回后须重新核验同一菜单；错误选择或画面变化时停止，不回退到固定选择。[真实模型预检](k3-board-bookmark-controls-preflight-20261215.md)不占正式槽位。

| 槽位 | 运行 ID | 板端结果目录名 |
| --- | --- | --- |
| 1 | `bookmark-model-172-1` | `bookmark-page-formal-172-1` |
| 2 | `bookmark-model-172-2` | `bookmark-page-formal-172-2` |
| 3 | `bookmark-model-172-3` | `bookmark-page-formal-172-3` |

每槽位只启动一次，使用独立的实际 SDDM 登录、冻结工作区和 Chromium 配置，保留失败。开跑前验证原桌面、启动独立回退；回退后复核原会话、选择器、配置归档、服务和试验进程清理。通过须同时满足：核验本槽位订单页、模型选中正确菜单项并记录耗时、通过绑定 MCP 确认书签栏并填写和完成一次保存、Chromium 正常退出、原冻结判分器通过，以及独立审计完整且错投和无关截图均为零。

| 组件 | 固定 SHA-256 |
| --- | --- |
| labwc | `f69254599b652004eb17b6bfc263332b94c0c3ae2aee6127f301a05a17105b0b` |
| OCU | `4d2398a80c9b062835fe1bf535bb59dbf667744a22501d4b1b7179dff5d56004` |
| 探针 | `6e19f2421d176c6936987748b5bde28cf39d1df79d870fe35a3ed4093a70abac` |
| 书签夹具 | `09e8e311b2a8c8b78c1721133c4759238870cdf9ced86707fddb83e64338523c` |
| 模型策略 | `7862b3b15c195aa64e73b5de675ee4c543baa9003b4502b6ba9b5782226faac2` |
| 模型中继 | `784dd2219f178e7f58ad67d4b5cc00b0b046597161140db803ef2f6638d6404f` |
| 冻结判分入口 | `f92fec21f6e23961b7e8ddaee4bd4e07bf79716f34f0f2b67e3284a741d89aa2` |
| 冻结依赖 | `ecd183950a159ae78f53a56e9eef8936fffbb2aa05e3c5c28f32ecb9a6dc6f9a` |
