# Fingerprint runtime comparison report

Generated: 2026-05-16 01:59:21 +0800

## Test matrix

- firefox_baseline: Playwright Firefox without extension or KunKun injection
- canvasblocker_xpi: Playwright Firefox with docs/CanvasBlocker@kkapsner.de.xpi installed in the Firefox profile extensions directory
- kunkun_old_f5a4f92: previous KunKun Ruln.py from commit f5a4f92 injected via context.add_init_script
- kunkun_current: current KunKun Ruln.py injected via context.add_init_script

## Pass rates

- canvasblocker_xpi: 9/12 = 75.0%
- kunkun_current: 16/16 = 100.0%
- kunkun_old_f5a4f92: 8/12 = 66.67%

## Key raw comparisons

### navigator.userAgent
- firefox_baseline: `"Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:148.0) Gecko/20100101 Firefox/148.0"`
- canvasblocker_xpi: `"Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:148.0) Gecko/20100101 Firefox/148.0"`
- kunkun_old_f5a4f92: `"Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36 QQ/9.1.35.28850 MQQBrowser/15.3 Mobile Safari/537.36 V1_AND_SQ_9.1.35_1028_YYB_D"`
- kunkun_current: `"Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36 QQ/9.1.35.28850 MQQBrowser/15.3 Mobile Safari/537.36 V1_AND_SQ_9.1.35_1028_YYB_D"`

### navigator.webdriver
- firefox_baseline: `true`
- canvasblocker_xpi: `true`
- kunkun_old_f5a4f92: `false`
- kunkun_current: `false`

### navigator.hasOscpu
- firefox_baseline: `true`
- canvasblocker_xpi: `true`
- kunkun_old_f5a4f92: `true`
- kunkun_current: `false`

### navigator.oscpu
- firefox_baseline: `"Intel Mac OS X 10.15"`
- canvasblocker_xpi: `"Intel Mac OS X 10.15"`
- kunkun_old_f5a4f92: `"Intel Mac OS X 10.15"`
- kunkun_current: `null`

### navigator.hasBuildID
- firefox_baseline: `true`
- canvasblocker_xpi: `true`
- kunkun_old_f5a4f92: `true`
- kunkun_current: `false`

### navigator.buildID
- firefox_baseline: `"20181001000000"`
- canvasblocker_xpi: `"20181001000000"`
- kunkun_old_f5a4f92: `"20181001000000"`
- kunkun_current: `null`

### navigator.hasMozConnection
- firefox_baseline: `false`
- canvasblocker_xpi: `false`
- kunkun_old_f5a4f92: `true`
- kunkun_current: `false`

### navigator.hasMozGetUserMedia
- firefox_baseline: `true`
- canvasblocker_xpi: `true`
- kunkun_old_f5a4f92: `true`
- kunkun_current: `false`

### canvas.dataUrlHash
- firefox_baseline: `"c16f3ecc4ceb9c1d8203d290718eebd91b3291a9dd0b1fb8bc8fca58fe7ffa40"`
- canvasblocker_xpi: `"71258c98b2b809e499e399327028da907d26dfbc052d41c01c106cad158504c6"`
- kunkun_old_f5a4f92: `"6c85ff1f92cfa7c23c49a0ff4cd470646e61f1b23cde57ffe7e05ecf5f36f270"`
- kunkun_current: `"6c85ff1f92cfa7c23c49a0ff4cd470646e61f1b23cde57ffe7e05ecf5f36f270"`

### canvas.dataUrlLength
- firefox_baseline: `6678`
- canvasblocker_xpi: `31270`
- kunkun_old_f5a4f92: `6866`
- kunkun_current: `6866`

### canvas.imageDataChecksum
- firefox_baseline: `866971588`
- canvasblocker_xpi: `869079522`
- kunkun_old_f5a4f92: `868818272`
- kunkun_current: `868818272`

### webgl.unmaskedVendor
- firefox_baseline: `"Apple"`
- canvasblocker_xpi: `"Apple"`
- kunkun_old_f5a4f92: `"Qualcomm"`
- kunkun_current: `"Qualcomm"`

### webgl.unmaskedRenderer
- firefox_baseline: `"Apple M1, or similar"`
- canvasblocker_xpi: `"Apple M1, or similar"`
- kunkun_old_f5a4f92: `"Adreno (TM) 730"`
- kunkun_current: `"Adreno (TM) 730"`

### webgl.pixelChecksum
- firefox_baseline: `5267264`
- canvasblocker_xpi: `5271606`
- kunkun_old_f5a4f92: `5265280`
- kunkun_current: `5265280`

### audio.checksum
- firefox_baseline: `0`
- canvasblocker_xpi: `-0.0`
- kunkun_old_f5a4f92: `-3e-06`
- kunkun_current: `-3e-06`

### geometry.integerRect
- firefox_baseline: `{"x": 10, "y": 20, "width": 120, "height": 40, "left": 10, "right": 130, "top": 20, "bottom": 60, "consistent": true}`
- canvasblocker_xpi: `{"x": 10, "y": 20, "width": 120, "height": 40, "left": 10, "right": 130, "top": 20, "bottom": 60, "consistent": true}`
- kunkun_old_f5a4f92: `{"x": 10, "y": 20, "width": 120, "height": 40, "left": 10, "right": 130, "top": 20, "bottom": 60, "consistent": true}`
- kunkun_current: `{"x": 10.003103378385683, "y": 20.003103378385685, "width": 120.00310337838569, "height": 40.00310337838568, "left": 10.003103378385683, "right": 130.00620675677138, "top": 20.003103378385685, "bottom": 60.00620675677136, "consistent": true}`

### geometry.fractionalRect
- firefox_baseline: `{"x": 10.25, "y": 20.5, "width": 123.39999389648438, "height": 45.600006103515625, "left": 10.25, "right": 133.64999389648438, "top": 20.5, "bottom": 66.10000610351562, "consistent": true}`
- canvasblocker_xpi: `{"x": 10.25, "y": 20.5, "width": 123.39584151953012, "height": 45.60255408644852, "left": 10.25, "right": 133.6458415195301, "top": 20.5, "bottom": 66.10255408644852, "consistent": true}`
- kunkun_old_f5a4f92: `{"x": 10.25, "y": 20.5, "width": 123.39999389648438, "height": 45.600006103515625, "left": 10.25, "right": 133.64999389648438, "top": 20.5, "bottom": 66.10000610351562, "consistent": true}`
- kunkun_current: `{"x": 10.253103378385683, "y": 20.503103378385685, "width": 123.40309727487006, "height": 45.603109481901306, "left": 10.253103378385683, "right": 133.65620065325575, "top": 20.503103378385685, "bottom": 66.10621286028699, "consistent": true}`

### textMetrics
- firefox_baseline: `{"width": 247.28334045410156, "actualBoundingBoxAscent": -0.9831414473684212, "actualBoundingBoxDescent": 12.834703947368421, "actualBoundingBoxLeft": -0.171875, "actualBoundingBoxRight": 247.55520833333333}`
- canvasblocker_xpi: `{"width": 247.2840599636444, "actualBoundingBoxAscent": -0.9827831301195817, "actualBoundingBoxDescent": 12.835320427712308, "actualBoundingBoxLeft": -0.17299469719783395, "actualBoundingBoxRight": 247.5575101479959}`
- kunkun_old_f5a4f92: `{"width": 247.28334045410156, "actualBoundingBoxAscent": -0.9831414473684212, "actualBoundingBoxDescent": 12.834703947368421, "actualBoundingBoxLeft": -0.171875, "actualBoundingBoxRight": 247.55520833333333}`
- kunkun_current: `{"width": 247.28644383248724, "actualBoundingBoxAscent": -0.9800380689827374, "actualBoundingBoxDescent": 12.837807325754104, "actualBoundingBoxLeft": -0.1687716216143161, "actualBoundingBoxRight": 247.558311711719}`

### svg
- firefox_baseline: `{"pathLength": 107.6336669921875, "pointX": 11.19708251953125, "pointY": 12.8428316116333, "textLength": 73.33333587646484, "bboxX": 3, "bboxWidth": 77.33333587646484}`
- canvasblocker_xpi: `{"pathLength": 107.63763400673842, "pointX": 11.19708251953125, "pointY": 12.8428316116333, "textLength": 73.3377366316969, "bboxX": 3, "bboxWidth": 77.33526339824473}`
- kunkun_old_f5a4f92: `{"pathLength": 107.6336669921875, "pointX": 11.19708251953125, "pointY": 12.8428316116333, "textLength": 73.33333587646484, "bboxX": 3, "bboxWidth": 77.33333587646484}`
- kunkun_current: `{"pathLength": 107.63677037057319, "pointX": 11.203289031982422, "pointY": 12.849038124084473, "textLength": 73.33643925485053, "bboxX": 3.003103378385684, "bboxWidth": 77.33643925485053}`

## Check details

- [PASS] canvasblocker_xpi :: canvas.toDataURL changed :: `"71258c98b2b809e499e399327028da907d26dfbc052d41c01c106cad158504c6"`
- [PASS] canvasblocker_xpi :: canvas.toDataURL stable :: `true`
- [PASS] canvasblocker_xpi :: canvas.getImageData changed :: `869079522`
- [PASS] canvasblocker_xpi :: canvas.toBlob changed :: `"99ee6247a7c4aab2e3a39bb7bef6bb3511d81871fd0a5d60c855722e557eb4a8"`
- [FAIL] canvasblocker_xpi :: webgl vendor/renderer non-baseline :: `["Apple", "Apple M1, or similar"]`
- [PASS] canvasblocker_xpi :: webgl.readPixels changed :: `5271606`
- [FAIL] canvasblocker_xpi :: audio checksum changed :: `-0.0`
- [FAIL] canvasblocker_xpi :: integer DOMRect changed :: `{"x": 10, "y": 20, "width": 120, "height": 40, "left": 10, "right": 130, "top": 20, "bottom": 60, "consistent": true}`
- [PASS] canvasblocker_xpi :: fractional DOMRect changed :: `{"x": 10.25, "y": 20.5, "width": 123.39584151953012, "height": 45.60255408644852, "left": 10.25, "right": 133.6458415195301, "top": 20.5, "bottom": 66.10255408644852, "consistent": true}`
- [PASS] canvasblocker_xpi :: DOMRect internally consistent :: `[true, true]`
- [PASS] canvasblocker_xpi :: TextMetrics changed :: `{"width": 247.2840599636444, "actualBoundingBoxAscent": -0.9827831301195817, "actualBoundingBoxDescent": 12.835320427712308, "actualBoundingBoxLeft": -0.17299469719783395, "actualBoundingBoxRight": 247.5575101479959}`
- [PASS] canvasblocker_xpi :: SVG readout changed :: `{"pathLength": 107.63763400673842, "pointX": 11.19708251953125, "pointY": 12.8428316116333, "textLength": 73.3377366316969, "bboxX": 3, "bboxWidth": 77.33526339824473}`
- [PASS] kunkun_old_f5a4f92 :: canvas.toDataURL changed :: `"6c85ff1f92cfa7c23c49a0ff4cd470646e61f1b23cde57ffe7e05ecf5f36f270"`
- [PASS] kunkun_old_f5a4f92 :: canvas.toDataURL stable :: `true`
- [PASS] kunkun_old_f5a4f92 :: canvas.getImageData changed :: `868818272`
- [PASS] kunkun_old_f5a4f92 :: canvas.toBlob changed :: `"6662cc2b2b41c56bba9a9795aa27e40a1710ebca59f4db7da5fc00327c05eadc"`
- [PASS] kunkun_old_f5a4f92 :: webgl vendor/renderer non-baseline :: `["Qualcomm", "Adreno (TM) 730"]`
- [PASS] kunkun_old_f5a4f92 :: webgl.readPixels changed :: `5265280`
- [PASS] kunkun_old_f5a4f92 :: audio checksum changed :: `-3e-06`
- [FAIL] kunkun_old_f5a4f92 :: integer DOMRect changed :: `{"x": 10, "y": 20, "width": 120, "height": 40, "left": 10, "right": 130, "top": 20, "bottom": 60, "consistent": true}`
- [FAIL] kunkun_old_f5a4f92 :: fractional DOMRect changed :: `{"x": 10.25, "y": 20.5, "width": 123.39999389648438, "height": 45.600006103515625, "left": 10.25, "right": 133.64999389648438, "top": 20.5, "bottom": 66.10000610351562, "consistent": true}`
- [PASS] kunkun_old_f5a4f92 :: DOMRect internally consistent :: `[true, true]`
- [FAIL] kunkun_old_f5a4f92 :: TextMetrics changed :: `{"width": 247.28334045410156, "actualBoundingBoxAscent": -0.9831414473684212, "actualBoundingBoxDescent": 12.834703947368421, "actualBoundingBoxLeft": -0.171875, "actualBoundingBoxRight": 247.55520833333333}`
- [FAIL] kunkun_old_f5a4f92 :: SVG readout changed :: `{"pathLength": 107.6336669921875, "pointX": 11.19708251953125, "pointY": 12.8428316116333, "textLength": 73.33333587646484, "bboxX": 3, "bboxWidth": 77.33333587646484}`
- [PASS] kunkun_current :: canvas.toDataURL changed :: `"6c85ff1f92cfa7c23c49a0ff4cd470646e61f1b23cde57ffe7e05ecf5f36f270"`
- [PASS] kunkun_current :: canvas.toDataURL stable :: `true`
- [PASS] kunkun_current :: canvas.getImageData changed :: `868818272`
- [PASS] kunkun_current :: canvas.toBlob changed :: `"6662cc2b2b41c56bba9a9795aa27e40a1710ebca59f4db7da5fc00327c05eadc"`
- [PASS] kunkun_current :: webgl vendor/renderer non-baseline :: `["Qualcomm", "Adreno (TM) 730"]`
- [PASS] kunkun_current :: webgl.readPixels changed :: `5265280`
- [PASS] kunkun_current :: audio checksum changed :: `-3e-06`
- [PASS] kunkun_current :: integer DOMRect changed :: `{"x": 10.003103378385683, "y": 20.003103378385685, "width": 120.00310337838569, "height": 40.00310337838568, "left": 10.003103378385683, "right": 130.00620675677138, "top": 20.003103378385685, "bottom": 60.00620675677136, "consistent": true}`
- [PASS] kunkun_current :: fractional DOMRect changed :: `{"x": 10.253103378385683, "y": 20.503103378385685, "width": 123.40309727487006, "height": 45.603109481901306, "left": 10.253103378385683, "right": 133.65620065325575, "top": 20.503103378385685, "bottom": 66.10621286028699, "consistent": true}`
- [PASS] kunkun_current :: DOMRect internally consistent :: `[true, true]`
- [PASS] kunkun_current :: TextMetrics changed :: `{"width": 247.28644383248724, "actualBoundingBoxAscent": -0.9800380689827374, "actualBoundingBoxDescent": 12.837807325754104, "actualBoundingBoxLeft": -0.1687716216143161, "actualBoundingBoxRight": 247.558311711719}`
- [PASS] kunkun_current :: SVG readout changed :: `{"pathLength": 107.63677037057319, "pointX": 11.203289031982422, "pointY": 12.849038124084473, "textLength": 73.33643925485053, "bboxX": 3.003103378385684, "bboxWidth": 77.33643925485053}`
- [PASS] kunkun_current :: KunKun keeps original QQ UA :: `"Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36 QQ/9.1.35.28850 MQQBrowser/15.3 Mobile Safari/537.36 V1_AND_SQ_9.1.35_1028_YYB_D"`
- [PASS] kunkun_current :: KunKun webdriver false :: `false`
- [PASS] kunkun_current :: KunKun hides Firefox-only oscpu/buildID for Chromium UA :: `[false, false]`
- [PASS] kunkun_current :: KunKun hides moz* for Chromium UA :: `[false, false]`
