# S6c 版本池补齐与可合成量（t18）

数据源：根库 DeviceDataDecode.json，sha256 dee311c7449516c1fe6612e35b79e15a5b7a8e7d30a8959d82c0128e29a36038，2,474 行。

## QQ 版本池

- android 34 条 / iphone 24 条；appid/build 34/34、24/24 有观测；android 29 条有 tbs/mqq（其余 UA 无该字段，留 null）。
- build 就是 V1_AND_SQ 的 sq_build；appid/tbs/mqq 均取同版本 UA 众数，不用壳常量兜底。

| 平台 | 版本 | 行数 | appid 观测 | tbs/mqq 观测 |
|---|---|---:|---|---|
| android | 8.8.68 | 1 | 537112567×1 | 045913×1；mqq 6.2×1 |
| android | 8.8.83 | 1 | 537114588×1 | 047102×1；mqq 6.2×1 |
| android | 9.0.50 | 1 | 537217922×1 | 047501×1；mqq 6.2×1 |
| android | 9.0.85 | 2 | 537236322×1, 537236332×1 | 047907×1, 047921×1；mqq 6.2×2 |
| android | 9.0.95 | 1 | 537242077×1 | 047501×1；mqq 6.2×1 |
| android | 9.1.0 | 3 | 537244895×1, 537244898×2 | 047919×1, 047925×1；mqq 6.2×2 |
| android | 9.1.20 | 1 | 537257415×1 | 047501×1；mqq 6.2×1 |
| android | 9.1.25 | 2 | 537260035×2 | - |
| android | 9.1.35 | 3 | 537265578×1, 537265581×1, 537265582×1 | 047501×1, 047907×1；mqq 6.2×2 |
| android | 9.1.50 | 2 | 537270036×1, 537270037×1 | 047921×1, 047925×1；mqq 6.2×2 |
| android | 9.1.65 | 2 | 537278305×2 | 047925×2；mqq 6.2×2 |
| android | 9.1.67 | 2 | 537284107×2 | 047921×1；mqq 6.2×1 |
| android | 9.1.70 | 1 | 537285953×1 | - |
| android | 9.1.75 | 1 | 537288313×1 | 047919×1；mqq 6.2×1 |
| android | 9.1.91 | 1 | 537294921×1 | - |
| android | 9.1.95 | 1 | 537297274×1 | 047501×1；mqq 6.2×1 |
| android | 9.1.97 | 1 | 537301756×1 | 047921×1；mqq 6.2×1 |
| android | 9.2.0 | 3 | 537303054×1, 537303056×1, 537303058×1 | 047501×1, 047919×2；mqq 6.2×3 |
| android | 9.2.5 | 4 | 537306612×1, 537306614×1, 537306618×2 | 047501×1, 047903×1, 047919×1, 047925×1；mqq 6.2×4 |
| android | 9.2.10 | 23 | 537309840×5, 537309841×2, 537309842×4, 537309843×4, 537309844×6, 537309882×2 | 047501×1, 047907×11, 047919×5；mqq 6.2×17 |
| android | 9.2.15 | 55 | 537312176×3, 537312178×11, 537312179×11, 537312180×7, 537312181×8, 537312182×14, 537312216×1 | 047501×8, 047907×26, 047919×18；mqq 6.2×52 |
| android | 9.2.20 | 3 | 537315788×1, 537315791×1, 537315792×1 | 047921×1；mqq 6.2×1 |
| android | 9.2.27 | 7 | 537323306×3, 537323307×2, 537323308×1, 537323309×1 | 047501×3, 047921×2, 047925×2；mqq 6.2×7 |
| android | 9.2.30 | 1 | 537324434×1 | 047925×1；mqq 6.2×1 |
| android | 9.2.35 | 1 | 537327451×1 | 047925×1；mqq 6.2×1 |
| android | 9.2.50 | 1 | 537330137×1 | - |
| android | 9.2.55 | 7 | 537333095×1, 537333097×2, 537333098×1, 537333099×3 | 047907×1, 047921×1, 047925×2；mqq 6.2×4 |
| android | 9.2.65 | 1 | 537339043×1 | - |
| android | 9.2.66 | 18 | 537339353×3, 537339355×5, 537339356×3, 537339357×1, 537339358×4, 537339359×2 | 047501×3, 047907×1, 047921×4, 047925×5；mqq 6.2×13 |
| android | 9.2.70 | 13 | 537341687×2, 537341688×3, 537341689×2, 537341690×3, 537341691×3 | 047501×1, 047925×5；mqq 6.2×6 |
| android | 9.2.75 | 7 | 537344685×2, 537344687×1, 537344688×2, 537344689×2 | 047907×1, 047921×3, 047925×1；mqq 6.2×5 |
| android | 9.2.80 | 18 | 537348293×1, 537348295×9, 537348298×5, 537348299×3 | 047921×2, 047925×2；mqq 6.2×4 |
| android | 9.2.85 | 267 | 537351302×1, 537351303×5, 537351304×70, 537351305×61, 537351306×43, 537351307×50, 537351308×33, 537351309×3, 537351310×1 | 046905×2, 047101×2, 047203×1, 047205×1, 047501×18, 047907×15, 047919×3, 047921×26, 047925×86；mqq 6.2×154 |
| android | 9.2.90 | 13 | 537353947×2, 537353948×2, 537353949×2, 537353950×2, 537353951×2, 537353952×2, 537353988×1 | 047907×1, 047921×3, 047925×3；mqq 6.2×7 |
| iphone | 9.0.8 | 1 | 537199228×1 | - |
| iphone | 9.0.30 | 1 | 537211376×1 | - |
| iphone | 9.0.50 | 1 | 537217080×1 | - |
| iphone | 9.1.2 | 1 | 537244255×1 | - |
| iphone | 9.1.55 | 1 | 537271845×1 | - |
| iphone | 9.1.60 | 1 | 537274646×1 | - |
| iphone | 9.1.75 | 2 | 537287317×2 | - |
| iphone | 9.1.91 | 1 | 537292092×1 | - |
| iphone | 9.1.95 | 1 | 537296282×1 | - |
| iphone | 9.1.97 | 1 | 537296480×1 | - |
| iphone | 9.2.0 | 1 | 537299174×1 | - |
| iphone | 9.2.12 | 2 | 537309046×2 | - |
| iphone | 9.2.15 | 6 | 537311208×6 | - |
| iphone | 9.2.20 | 1 | 537314818×1 | - |
| iphone | 9.2.25 | 9 | 537317157×8 | - |
| iphone | 9.2.30 | 1 | 537320767×1 | - |
| iphone | 9.2.31 | 9 | 537320855×9 | - |
| iphone | 9.2.50 | 1 | 537329127×1 | - |
| iphone | 9.2.55 | 1 | 537332125×1 | - |
| iphone | 9.2.66 | 5 | 537338161×5 | - |
| iphone | 9.2.75 | 6 | 537343715×6 | - |
| iphone | 9.2.80 | 4 | 537347325×4 | - |
| iphone | 9.2.85 | 108 | 537350334×108 | - |
| iphone | 9.2.90 | 7 | 537352978×7 | - |

### QQ appid/tbs 多值冲突（同版本多值取众数，完整观测在 pool[].notes）

| 平台 | 版本 | 选择结果 |
|---|---|---|
| android | 8.8.68 | QQ/20.1; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 8.8.83 | QQ/20.1; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.0.50 | QQ/20.1; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.0.85 | QQ/20.1; appid 观测 2 个取 537236322（537236322×1, 537236332×1）; tbs 观测 2 个取 047907（047907×1, 047921×1）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.0.95 | QQ/20.1; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.0 | QQ/20.1; appid 观测 2 个取 537244898（537244895×1, 537244898×2）; tbs 观测 2 个取 047919（047919×1, 047925×1）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.20 | QQ/9.1.20.21395; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.25 | QQ/9.1.25.21820; build=sq_build；appid 为同版本 UA 观测；tbs/mqq 无观测，留 null |
| android | 9.1.35 | QQ/9.1.35.22670; appid 观测 3 个取 537265578（537265578×1, 537265581×1, 537265582×1）; tbs 观测 2 个取 047501（047501×1, 047907×1）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.50 | QQ/9.1.50.23520; appid 观测 2 个取 537270036（537270036×1, 537270037×1）; tbs 观测 2 个取 047921（047921×1, 047925×1）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.65 | QQ/9.1.65.24795; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.67 | QQ/9.1.67.25220; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.70 | QQ/9.1.70.25645; build=sq_build；appid 为同版本 UA 观测；tbs/mqq 无观测，留 null |
| android | 9.1.75 | QQ/9.1.75.26070; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.91 | QQ/9.1.91.26645; build=sq_build；appid 为同版本 UA 观测；tbs/mqq 无观测，留 null |
| android | 9.1.95 | QQ/9.1.95.27050; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.1.97 | QQ/9.1.97.27900; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.0 | QQ/9.2.0.28325; appid 观测 3 个取 537303054（537303054×1, 537303056×1, 537303058×1）; tbs 观测 2 个取 047919（047501×1, 047919×2）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.5 | QQ/9.2.5.28755; appid 观测 3 个取 537306618（537306612×1, 537306614×1, 537306618×2）; tbs 观测 4 个取 047501（047501×1, 047903×1, 047919×1, 047925×1）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.10 | QQ/9.2.10.29175; appid 观测 6 个取 537309844（537309840×5, 537309841×2, 537309842×4, 537309843×4, 537309844×6, 537309882×2）; tbs 观测 3 个取 047907（047501×1, 047907×11, 047919×5）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.15 | QQ/9.2.15.29600; appid 观测 7 个取 537312182（537312176×3, 537312178×11, 537312179×11, 537312180×7, 537312181×8, 537312182×14, 537312216×1）; tbs 观测 3 个取 047907（047501×8, 047907×26, 047919×18）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.20 | QQ/9.2.20.30025; appid 观测 3 个取 537315788（537315788×1, 537315791×1, 537315792×1）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.27 | QQ/9.2.27.31300; appid 观测 4 个取 537323306（537323306×3, 537323307×2, 537323308×1, 537323309×1）; tbs 观测 3 个取 047501（047501×3, 047921×2, 047925×2）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.30 | QQ/9.2.30.31725; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.35 | QQ/9.2.35.32150; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.50 | QQ/9.2.50.32575; build=sq_build；appid 为同版本 UA 观测；tbs/mqq 无观测，留 null |
| android | 9.2.55 | QQ/9.2.55.33000; appid 观测 4 个取 537333099（537333095×1, 537333097×2, 537333098×1, 537333099×3）; tbs 观测 3 个取 047925（047907×1, 047921×1, 047925×2）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.65 | QQ/9.2.65.33850; build=sq_build；appid 为同版本 UA 观测；tbs/mqq 无观测，留 null |
| android | 9.2.66 | QQ/9.2.66.33870; appid 观测 6 个取 537339355（537339353×3, 537339355×5, 537339356×3, 537339357×1, 537339358×4, 537339359×2）; tbs 观测 4 个取 047925（047501×3, 047907×1, 047921×4, 047925×5）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.70 | QQ/9.2.70.34275; appid 观测 5 个取 537341688（537341687×2, 537341688×3, 537341689×2, 537341690×3, 537341691×3）; tbs 观测 2 个取 047925（047501×1, 047925×5）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.75 | QQ/9.2.75.34700; appid 观测 4 个取 537344685（537344685×2, 537344687×1, 537344688×2, 537344689×2）; tbs 观测 3 个取 047921（047907×1, 047921×3, 047925×1）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.80 | QQ/9.2.80.35125; appid 观测 4 个取 537348295（537348293×1, 537348295×9, 537348298×5, 537348299×3）; tbs 观测 2 个取 047921（047921×2, 047925×2）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.85 | QQ/9.2.85.35550; appid 观测 9 个取 537351304（537351302×1, 537351303×5, 537351304×70, 537351305×61, 537351306×43, 537351307×50, 537351308×33, 537351309×3, 537351310×1）; tbs 观测 9 个取 047925（046905×2, 047101×2, 047203×1, 047205×1, 047501×18, 047907×15, 047919×3, 047921×26, 047925×86）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| android | 9.2.90 | QQ/9.2.90.35975; appid 观测 7 个取 537353947（537353947×2, 537353948×2, 537353949×2, 537353950×2, 537353951×2, 537353952×2, 537353988×1）; tbs 观测 3 个取 047921（047907×1, 047921×3, 047925×3）; build=sq_build；appid/tbs/mqq 均为同版本 UA 观测 |
| iphone | 9.0.8 | QQ/20.1.5; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.0.30 | QQ/20.1.5; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.0.50 | QQ/20.1.5; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.1.2 | QQ/20.1.5; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.1.55 | QQ/20.1.5; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.1.60 | QQ/20.1.5; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.1.75 | QQ/9.1.75.604; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.1.91 | QQ/9.1.91.607; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.1.95 | QQ/9.1.95.613; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.1.97 | QQ/9.1.97.606; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.0 | QQ/9.2.0.609; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.12 | QQ/9.2.12.623; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.15 | QQ/9.2.15.612; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.20 | QQ/9.2.20.612; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.25 | QQ/9.2.25.606; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.30 | QQ/9.2.30.608; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.31 | QQ/9.2.31.610; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.50 | QQ/9.2.50.608; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.55 | QQ/9.2.55.613; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.66 | QQ/9.2.66.625; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.75 | QQ/9.2.75.608; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.80 | QQ/9.2.80.606; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.85 | QQ/9.2.85.609; build=sq_build；appid 为同版本 UA 观测 |
| iphone | 9.2.90 | QQ/9.2.90.610; build=sq_build；appid 为同版本 UA 观测 |

## browser.android（系统浏览器）

- 入池 79 个品牌段组合，14 个 Chrome 主版本。
- 只取非 wv、品牌段 HuaweiBrowser/XiaoMi/MiuiBrowser/VivoBrowser 的 286 行；UCBrowser 99、HeyTapBrowser 42、无品牌 114、Samsung/EdgA 2 不登记；wv 316 行见 webview。

| Chrome 主版本 | 行数 | chrome_version | 品牌段数 | 样例品牌 |
|---|---:|---|---:|---|
| 99 | 2 | 99.0.4844.88 | 2 | HuaweiBrowser/14.0.2.313, HuaweiBrowser/14.0.2.317 |
| 109 | 1 | 109.0.5414.118 | 1 | XiaoMi/MiuiBrowser/18.2.240613 |
| 114 | 22 | 114.0.5735.196 | 3 | HuaweiBrowser/16.0.9.303, HuaweiBrowser/17.0.4.302, HuaweiBrowser/17.0.4.303 |
| 120 | 1 | 120.0.6099.193 | 1 | XiaoMi/MiuiBrowser/20.14.1020318 |
| 121 | 1 | 121.0.6167.71 | 1 | XiaoMi/MiuiBrowser/20.15.1020403 |
| 122 | 2 | 122.0.6261.119 | 2 | XiaoMi/MiuiBrowser/19.3.70417, XiaoMi/MiuiBrowser/20.2.80902 |
| 126 | 1 | 126.0.6478.71 | 1 | HuaweiBrowser/16.0.5.311 |
| 130 | 2 | 130.0.6723.103 | 2 | HuaweiBrowser/16.0.8.304, XiaoMi/MiuiBrowser/20.12.2000209 |
| 131 | 62 | 131.0.6778.200 | 30 | HuaweiBrowser/16.0.4.303, VivoBrowser/27.1.1.1, VivoBrowser/27.2.10.4 |
| 132 | 2 | 132.0.0.0 | 2 | HuaweiBrowser/6.1.4.303, HuaweiBrowser/6.1.4.321 |
| 134 | 83 | 134.0.6998.136 | 12 | HuaweiBrowser/16.0.4.303, HuaweiBrowser/16.0.5.300, HuaweiBrowser/16.0.5.311 |
| 135 | 21 | 135.0.7049.79 | 9 | XiaoMi/MiuiBrowser/20.12.1030209, XiaoMi/MiuiBrowser/20.12.1030226, XiaoMi/MiuiBrowser/20.14.1020318 |
| 138 | 85 | 138.0.7204.180 | 12 | HuaweiBrowser/16.0.4.303, HuaweiBrowser/16.0.5.300, HuaweiBrowser/16.0.5.311 |
| 140 | 1 | 140.0.7339.207 | 1 | XiaoMi/MiuiBrowser/20.14.1020318 |

## webview.android

- 入池 316 行 / 30 个 Chrome 主版本；只取带 ; wv) 的 UA。

| Chrome 主版本 | 行数 | chrome_version |
|---|---:|---|
| 75 | 1 | 75.0.3770.156 |
| 81 | 2 | 81.0.4044.138 |
| 83 | 12 | 83.0.4103.106 |
| 87 | 3 | 87.0.4280.141 |
| 88 | 1 | 88.0.4324.93 |
| 92 | 1 | 92.0.4515.105 |
| 96 | 1 | 96.0.4664.104 |
| 97 | 37 | 97.0.4692.98 |
| 99 | 12 | 99.0.4844.88 |
| 101 | 3 | 101.0.4951.74 |
| 103 | 10 | 103.0.5060.129 |
| 104 | 1 | 104.0.5112.97 |
| 114 | 44 | 114.0.5735.196 |
| 116 | 15 | 116.0.0.0 |
| 117 | 3 | 117.0.0.0 |
| 118 | 2 | 118.0.0.0 |
| 120 | 4 | 120.0.6099.193 |
| 121 | 1 | 121.0.6167.71 |
| 126 | 10 | 126.0.6478.71 |
| 128 | 1 | 128.0.6613.127 |
| 130 | 4 | 130.0.6723.86 |
| 131 | 1 | 131.0.6778.260 |
| 134 | 44 | 134.0.6998.136 |
| 135 | 2 | 135.0.7049.78 |
| 137 | 11 | 137.0.7151.115 |
| 138 | 81 | 138.0.7204.179 |
| 140 | 1 | 140.0.7339.207 |
| 143 | 6 | 143.0.7499.192 |
| 144 | 1 | 144.0.7559.59 |
| 147 | 1 | 147.0.7727.137 |

## 可合成台数 before / after（当前 compiler dry-run）

| 壳 | before（t16 背景） | after（t18 数据 + 当前 compiler） | 主要失败 |
|---|---:|---:|---|
| wechat.android | 630/670 | 626/670 | ua.missing_build ×44 |
| wechat.ios | 21/21 | 21/21 | — |
| qq.android | 0/670 | 289/670 | ua.missing_pixel_width ×437；ua.missing_build ×8 |
| qq.ios | 0/21 | 20/21 | ua.missing_pixel_width ×28 |
| browser.android | 0/670 | 277/670 | ua.linkage_mismatch ×252；chrome_below_min_sdk ×159；missing_build ×32 |
| safari.ios | 0/21 | 0/21 | version_pool_missing（t19 负责，不建池） |
| soul.android | 630/670 | 626/670 | ua.missing_build ×44 |
| soul.ios | 21/21 | 21/21 | — |
| webview.android | 0/670 | 78/670 | ua.linkage_mismatch ×680；chrome_below_min_sdk ×49；missing_build ×6 |

说明：wechat/soul 的 626 是当前 compiler dry-run 实测（t16 背景为 630），差异来自 t7 compiler 演进中的计数，不是版本池改动；qq.android 由 0 提升到 289，browser/webview 由 0 提升到 277/78。browser/webview 的 linkage_mismatch 来自pool.chrome_version 与 shell variants 固定常量尚未在 t7 收口；数据已按根库观测写入，t7 可直接消费。

## 池结构说明

- browser/webview 的 app 值是 browser/webview（version.schema 的 app 枚举目前仍是wechat/qq/soul；本任务按约束未改 schema/validator，t7/spec-core 消费这两份池）。
- browser entry：ver=Chrome 主版本，chrome_version=该主版本全版本众数，brands=[{name,version,weight}]；webview entry：ver=Chrome 主版本，chrome_version 同。
- 两份池 ratio 合计=1（±1e-6）；1,000 条取样与 quantize_ratio 逐项相等。
