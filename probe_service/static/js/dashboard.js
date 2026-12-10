/**
 * KunKun 设备指纹管理看板控制脚本
 */
let currentComparingSampleId = null;
let currentDetailJson = null;

// 初始化加载
window.addEventListener('DOMContentLoaded', () => {
    loadDashboardData();
});

// 加载看板整体数据
async function loadDashboardData() {
    await Promise.all([loadStats(), loadSamples()]);
}

// 加载概览统计
async function loadStats() {
    try {
        const res = await fetch('/api/probe/stats');
        const data = await res.json();

        document.getElementById('stat-total').innerText = data.totalSamples || 0;

        const apps = data.appBreakdown || {};
        const soulCount = apps['Soul'] || 0;
        const wxCount = (apps['WeChat'] || 0) + (apps['QQ'] || 0);

        document.getElementById('stat-soul').innerText = soulCount;
        document.getElementById('stat-wx-qq').innerText = wxCount;

        const os = data.osBreakdown || {};
        const total = data.totalSamples || 0;
        const mobileTotal = (os['iOS'] || 0) + (os['Android'] || 0);
        const mobilePct = total > 0 ? Math.round((mobileTotal / total) * 100) : 0;
        document.getElementById('stat-mobile-pct').innerText = mobilePct + '%';
    } catch (e) {
        console.error('加载统计失败', e);
    }
}

// 分页与条件加载样本列表
async function loadSamples() {
    const tbody = document.getElementById('samples-tbody');
    const appFilter = document.getElementById('filter-app').value;
    const osFilter = document.getElementById('filter-os').value;

    let url = `/api/probe/samples?limit=100`;
    if (appFilter) url += `&app_filter=${encodeURIComponent(appFilter)}`;
    if (osFilter) url += `&os_filter=${encodeURIComponent(osFilter)}`;

    try {
        const res = await fetch(url);
        const data = await res.json();
        const samples = data.samples || [];

        if (samples.length === 0) {
            tbody.innerHTML = `<tr><td colspan="10" style="text-align: center; color: var(--text-muted); padding: 40px;">暂无采集样本记录。请用手机在微信/Soul/浏览器中打开首页采集。</td></tr>`;
            return;
        }

        tbody.innerHTML = samples.map(s => {
            const appClass = ['Soul', 'WeChat', 'QQ', 'Douyin', 'Xiaohongshu'].includes(s.app_detected) ? s.app_detected : 'Browser';
            return `
                <tr>
                    <td><input type="checkbox" class="sample-checkbox" value="${s.id}"></td>
                    <td><strong>#${s.id}</strong></td>
                    <td style="color: var(--text-muted); font-size: 0.8rem;">${s.created_at}</td>
                    <td><span class="app-badge ${appClass}">${s.app_detected}</span></td>
                    <td>${s.os_name} <span style="color: var(--text-muted); font-size: 0.75rem;">(${s.browser_name})</span></td>
                    <td>${s.screen_resolution}</td>
                    <td>${s.pixel_ratio}</td>
                    <td style="max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;" title="${s.renderer}">${s.renderer}</td>
                    <td style="font-family: var(--font-mono); font-size: 0.8rem;">${s.client_ip}</td>
                    <td>
                        <button class="action-btn" onclick="viewDetail(${s.id})">🔍 详情</button>
                        <button class="action-btn" onclick="openCompare(${s.id}, '${s.app_detected.toLowerCase()}')">⚖️ 对比</button>
                        <button class="action-btn" onclick="openSingleExport(${s.id})">📤 导出</button>
                        <button class="action-btn danger" onclick="deleteSample(${s.id})">🗑️</button>
                    </td>
                </tr>
            `;
        }).join('');
    } catch (e) {
        tbody.innerHTML = `<tr><td colspan="10" style="text-align: center; color: var(--accent-red); padding: 20px;">加载数据失败: ${e.message}</td></tr>`;
    }
}

// 全选/反选
function toggleSelectAll(master) {
    const boxes = document.querySelectorAll('.sample-checkbox');
    boxes.forEach(b => b.checked = master.checked);
}

// 查看原始 JSON 详情
async function viewDetail(sampleId) {
    try {
        const res = await fetch(`/api/probe/samples/${sampleId}`);
        const data = await res.json();
        currentDetailJson = data;

        document.getElementById('modal-detail-title').innerText = `样本 #${sampleId} 完整 Payload 详情`;
        document.getElementById('modal-detail-json').innerText = JSON.stringify(data, null, 2);
        openModal('modal-detail');
    } catch (e) {
        alert('加载样本详情失败: ' + e.message);
    }
}

function copyDetailJson() {
    if (!currentDetailJson) return;
    navigator.clipboard.writeText(JSON.stringify(currentDetailJson, null, 2)).then(() => {
        alert('已复制 JSON 到剪贴板！');
    });
}

// 打开 KunKun 仿真对比模态框
async function openCompare(sampleId, hintApp) {
    currentComparingSampleId = sampleId;
    let mode = 'soul';
    if (hintApp && hintApp.includes('wechat')) mode = 'wechat';
    else if (hintApp && hintApp.includes('qq')) mode = 'qq';
    else if (hintApp && hintApp.includes('browser')) mode = 'browser';

    document.getElementById('compare-mode-select').value = mode;
    await executeCompare(sampleId, mode);
    openModal('modal-compare');
}

async function rerunCompare() {
    if (!currentComparingSampleId) return;
    const mode = document.getElementById('compare-mode-select').value;
    await executeCompare(currentComparingSampleId, mode);
}

async function executeCompare(sampleId, mode) {
    document.getElementById('modal-compare-title').innerText = `样本 #${sampleId} 与 KunKun [${mode.toUpperCase()}] 仿真指纹对比`;
    const scoreEl = document.getElementById('compare-score');
    scoreEl.innerText = '计算中...';

    try {
        const res = await fetch('/api/probe/compare', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sampleId: sampleId, kunkunMode: mode }),
        });
        const result = await res.json();

        scoreEl.innerText = result.fidelityScore + '%';
        scoreEl.style.color = result.fidelityScore >= 80 ? '#22c55e' : (result.fidelityScore >= 60 ? '#f59e0b' : '#ef4444');

        document.getElementById('compare-counts').innerText =
            `完全吻合: ${result.matchedCount} 项 | 存在差异: ${result.diffCount} 项 (关键差异: ${result.criticalDiffs} 项)`;

        // 顶象 Token 捕获展示
        const dxBanner = document.getElementById('compare-dxtoken-banner');
        if (result.dxToken) {
            dxBanner.style.display = 'block';
            document.getElementById('compare-dxtoken-text').innerText = result.dxToken;
        } else {
            dxBanner.style.display = 'none';
        }

        // 建议列表
        const sugBox = document.getElementById('compare-suggestions-box');
        const sugList = document.getElementById('compare-suggestions-list');
        if (result.suggestions && result.suggestions.length > 0) {
            sugBox.style.display = 'block';
            sugList.innerHTML = result.suggestions.map(s => `<li>${s}</li>`).join('');
        } else {
            sugBox.style.display = 'none';
        }

        // 渲染对比明细表
        const allItems = [...(result.diffs || []), ...(result.matches || [])];
        const tbody = document.getElementById('compare-tbody');

        tbody.innerHTML = allItems.map(item => {
            const isMatch = item.matched;
            const isCrit = item.critical;
            const rowClass = isMatch ? 'diff-row match' : (isCrit ? 'diff-row critical-mismatch' : 'diff-row mismatch');
            const statusHtml = isMatch
                ? `<span style="color: #22c55e; font-weight: 600;">✅ 吻合</span>`
                : (isCrit
                    ? `<span style="color: #ef4444; font-weight: 700;">❌ 关键差异</span>`
                    : `<span style="color: #f59e0b; font-weight: 600;">⚠️ 差异</span>`);

            return `
                <tr class="${rowClass}">
                    <td><strong>${item.category}</strong></td>
                    <td style="font-family: var(--font-mono); font-size: 0.8rem;">${item.field}</td>
                    <td style="font-family: var(--font-mono); font-size: 0.8rem; word-break: break-all;">${formatVal(item.real)}</td>
                    <td style="font-family: var(--font-mono); font-size: 0.8rem; word-break: break-all;">${formatVal(item.simulated)}</td>
                    <td>${statusHtml}</td>
                </tr>
            `;
        }).join('');

    } catch (e) {
        alert('对比计算失败: ' + e.message);
    }
}

function formatVal(v) {
    if (v === null || v === undefined) return '<span style="color: #64748b;">(空)</span>';
    if (typeof v === 'boolean') return v ? 'true' : 'false';
    if (typeof v === 'object') return JSON.stringify(v);
    return String(v);
}

// 单个样本导出
function openSingleExport(sampleId) {
    document.getElementById('export-sample-ids').value = sampleId;
    document.getElementById('export-result-box').style.display = 'none';
    openModal('modal-export');
}

// 批量导出
function openBatchExportModal() {
    const checked = Array.from(document.querySelectorAll('.sample-checkbox:checked')).map(b => parseInt(b.value));
    if (checked.length === 0) {
        alert('请先在表格左侧勾选至少一个待导出的样本！');
        return;
    }
    document.getElementById('export-sample-ids').value = checked.join(', ');
    document.getElementById('export-result-box').style.display = 'none';
    openModal('modal-export');
}

// 执行导出请求
async function executeExport() {
    const idsStr = document.getElementById('export-sample-ids').value;
    const ids = idsStr.split(',').map(s => parseInt(s.trim())).filter(n => !isNaN(n));
    const targetMode = document.getElementById('export-mode').value;
    const append = document.getElementById('export-append-checkbox').checked;

    if (ids.length === 0) {
        alert('未指定有效的样本 ID');
        return;
    }

    const btn = document.getElementById('btn-execute-export');
    btn.disabled = true;
    btn.innerText = '正在导出...';

    try {
        const res = await fetch('/api/probe/export', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                sampleIds: ids,
                targetMode: targetMode,
                appendToKunKun: append,
            }),
        });
        const result = await res.json();

        const resBox = document.getElementById('export-result-box');
        resBox.style.display = 'block';
        document.getElementById('export-result-text').innerText =
            `🎉 导出成功！\n- 导出总样本数: ${result.totalExported}\n- 归类模式分布: ${JSON.stringify(result.modesExported, null, 2)}\n- 直接合并写入 DeviceDataDecode.json: ${result.appendedToFile ? '✅ 已写入' : '❌ 未勾选写入'}`;
    } catch (e) {
        alert('导出失败: ' + e.message);
    } finally {
        btn.disabled = false;
        btn.innerText = '立即导出';
    }
}

// 删除样本
async function deleteSample(sampleId) {
    if (!confirm(`确定要删除样本 #${sampleId} 吗？`)) return;

    try {
        const res = await fetch(`/api/probe/samples/${sampleId}`, { method: 'DELETE' });
        const result = await res.json();
        if (result.success) {
            await loadDashboardData();
        } else {
            alert('删除失败');
        }
    } catch (e) {
        alert('删除失败: ' + e.message);
    }
}

// 模态框控制
function openModal(id) {
    document.getElementById(id).classList.add('active');
}

function closeModal(id) {
    document.getElementById(id).classList.remove('active');
}
