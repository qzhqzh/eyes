/* Standalone Docker Services grouped card board */
(() => {
    const app = document.getElementById('docker-board-app');
    if (!app) return;
    const csrfToken = app.dataset.csrfToken || '';

    const statsEl = document.getElementById('docker-stats');
    const boardEl = document.getElementById('docker-board');
    const messageEl = document.getElementById('docker-message');
    const searchInput = document.getElementById('docker-search');
    const stateFilter = document.getElementById('docker-state-filter');
    const groupFilter = document.getElementById('docker-group-filter');
    const categoryFilter = document.getElementById('docker-category-filter');
    const retentionFilter = document.getElementById('docker-retention-filter');
    const clearFiltersBtn = document.getElementById('docker-clear-filters');
    const refreshBtn = document.getElementById('docker-refresh');
    const createGroupBtn = document.getElementById('docker-create-group');
    const expandAllBtn = document.getElementById('docker-expand-all');
    const collapseAllBtn = document.getElementById('docker-collapse-all');
    const modeButtons = [...document.querySelectorAll('[data-view-mode]')];

    const batchBar = document.getElementById('docker-batch-bar');
    const batchCount = document.getElementById('docker-batch-count');
    const batchGroupSelect = document.getElementById('docker-batch-group');
    const batchApplyBtn = document.getElementById('docker-batch-apply');
    const batchSelectVisibleBtn = document.getElementById('docker-batch-select-visible');
    const batchClearBtn = document.getElementById('docker-batch-clear');

    const groupDialog = document.getElementById('docker-group-dialog');
    const groupDialogTitle = document.getElementById('docker-group-dialog-title');
    const groupForm = document.getElementById('docker-group-form');
    const groupColorOptions = document.getElementById('docker-color-options');
    const groupError = document.getElementById('docker-group-error');
    const groupCancelBtn = document.getElementById('docker-group-cancel');

    const deleteDialog = document.getElementById('docker-delete-dialog');
    const deleteCopy = document.getElementById('docker-delete-copy');
    const deleteError = document.getElementById('docker-delete-error');
    const deleteCancelBtn = document.getElementById('docker-delete-cancel');
    const deleteConfirmBtn = document.getElementById('docker-delete-confirm');

    const annotationDialog = document.getElementById('docker-annotation-dialog');
    const annotationForm = document.getElementById('docker-annotation-form');
    const annotationError = document.getElementById('docker-annotation-error');
    const annotationCancelBtn = document.getElementById('docker-annotation-cancel');
    const annotationResetBtn = document.getElementById('docker-annotation-reset');

    const COLOR_HEX = {
        indigo: '#6366f1',
        emerald: '#10b981',
        amber: '#f59e0b',
        rose: '#f43f5e',
        sky: '#38bdf8',
        violet: '#a78bfa',
        slate: '#64748b',
    };
    const STATE_LABEL = {
        running: '运行中',
        exited: '已退出',
        created: '已创建',
        paused: '已暂停',
        restarting: '重启中',
        dead: '已失效',
        removing: '移除中',
        unknown: '未知',
    };
    const HEALTH_LABEL = {
        healthy: '健康',
        unhealthy: '不健康',
        starting: '检查中',
    };

    let payload = null;
    let viewMode = 'custom';
    let loaded = false;
    let loading = false;
    let pollTimer = null;
    let refreshPending = false;
    let saving = false;
    let editingGroupId = null;
    let deletingGroup = null;
    let editingAnnotation = null;
    let draggedCardId = null;

    const collapsedSections = new Set();
    const selectedIds = new Set();
    const filters = {
        search: '',
        state: '',
        group: '',
        category: '',
        retention: '',
    };

    const safe = value => String(value ?? '').replace(/[&<>"']/g, ch => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));

    const categories = () => payload?.annotation_options?.categories || {};
    const retentions = () => payload?.annotation_options?.retentions || {};
    const groupColors = () => payload?.group_colors || {
        indigo: '靛蓝', emerald: '翠绿', amber: '琥珀', rose: '玫红', sky: '天蓝', violet: '紫罗兰', slate: '石板灰',
    };
    const emptyAnnotation = () => ({ category: 'unclassified', retention: 'unclassified', tags: [], notes: '' });

    function optionsHtml(entries, selected, firstLabel = null) {
        const prefix = firstLabel === null ? '' : `<option value="">${safe(firstLabel)}</option>`;
        return prefix + entries.map(([val, label]) =>
            `<option value="${safe(val)}" ${String(selected) === String(val) ? 'selected' : ''}>${safe(label)}</option>`
        ).join('');
    }

    function allCards() {
        if (!payload) return [];
        const list = [];
        for (const group of payload.groups || []) {
            for (const item of group.containers || []) list.push(item);
        }
        for (const item of payload.ungrouped?.containers || []) list.push(item);
        return list;
    }

    function findCardById(identity) {
        return allCards().find(item => item.identity === identity) || null;
    }

    function findProjectByKey(projectKey) {
        return (payload?.projects || []).find(p => p.key === projectKey) || null;
    }

    function cardTarget(card) {
        if (card.service_key) {
            return { target_type: 'service', target_key: card.service_key };
        }
        return { target_type: 'container', target_key: card.identity };
    }

    function matchState(card, stateVal) {
        if (!stateVal) return true;
        if (stateVal === 'inactive') return card.state !== 'running';
        if (stateVal === 'unhealthy') return card.health === 'unhealthy';
        return card.state === stateVal;
    }

    function matchFilters(card) {
        if (!matchState(card, filters.state)) return false;
        const ann = card.annotation || emptyAnnotation();
        if (filters.category && ann.category !== filters.category) return false;
        if (filters.retention && ann.retention !== filters.retention) return false;
        if (filters.group === '__ungrouped__' && card.group_id !== null) return false;
        if (filters.group && filters.group !== '__ungrouped__' && String(card.group_id) !== String(filters.group)) return false;
        if (filters.search) {
            const q = filters.search.toLocaleLowerCase();
            const haystack = [
                card.name,
                card.service,
                card.id,
                card.image,
                card.project_name,
                ...(card.ports || []),
                ann.notes,
                ...(ann.tags || []),
            ];
            if (!haystack.some(v => String(v || '').toLocaleLowerCase().includes(q))) return false;
        }
        return true;
    }

    function syncFilterDropdowns() {
        const groups = payload?.groups || [];
        const groupEntries = [
            ...groups.map(g => [String(g.id), `${g.name} (${g.summary?.total ?? 0})`]),
            ['__ungrouped__', `未分组 (${payload?.ungrouped?.summary?.total ?? 0})`],
        ];
        if (filters.group && filters.group !== '__ungrouped__' && !groups.some(g => String(g.id) === String(filters.group))) {
            filters.group = '';
        }
        groupFilter.innerHTML = optionsHtml(groupEntries, filters.group, '全部分组');
        categoryFilter.innerHTML = optionsHtml(Object.entries(categories()), filters.category, '全部分类');
        retentionFilter.innerHTML = optionsHtml(Object.entries(retentions()), filters.retention, '全部保留要求');

        const batchEntries = [
            ...groups.map(g => [String(g.id), `移入：${g.name}`]),
            ['__ungrouped__', '移出到「未分组」'],
        ];
        const prevBatch = batchGroupSelect.value;
        batchGroupSelect.innerHTML = optionsHtml(batchEntries, prevBatch || (groups[0] ? String(groups[0].id) : '__ungrouped__'));
    }

    function updateBatchBar() {
        // Prune selected IDs that no longer exist
        const present = new Set(allCards().map(c => c.identity));
        for (const id of [...selectedIds]) {
            if (!present.has(id)) selectedIds.delete(id);
        }
        if (selectedIds.size === 0) {
            batchBar.hidden = true;
            return;
        }
        batchBar.hidden = false;
        batchCount.textContent = `已选 ${selectedIds.size} 个容器`;
    }

    function renderStats() {
        const summary = payload?.meta?.has_snapshot ? payload.summary : null;
        if (!summary) {
            statsEl.innerHTML = '';
            return;
        }
        const cards = [
            { label: '全部容器', value: summary.total, cls: '', action: 'all', pressed: !filters.state && !filters.group },
            { label: '运行中', value: summary.running, cls: 'is-running', action: 'running', pressed: filters.state === 'running' },
            { label: '已停机 / 非运行', value: summary.inactive, cls: 'is-stopped', action: 'inactive', pressed: filters.state === 'inactive' },
            { label: '不健康', value: summary.unhealthy, cls: summary.unhealthy > 0 ? 'is-unhealthy' : '', action: 'unhealthy', pressed: filters.state === 'unhealthy' },
            { label: '自定义分组', value: summary.groups ?? (payload.groups?.length || 0), cls: '', action: 'custom', pressed: false },
            { label: '未分组容器', value: summary.ungrouped ?? (payload.ungrouped?.summary?.total || 0), cls: '', action: 'ungrouped', pressed: filters.group === '__ungrouped__' },
        ];
        statsEl.innerHTML = cards.map(item => `
            <button type="button" class="docker-stat-card ${item.cls}" data-stat-action="${item.action}" aria-pressed="${item.pressed ? 'true' : 'false'}">
                <span>${safe(item.label)}</span>
                <strong>${safe(item.value)}</strong>
            </button>
        `).join('');
    }

    function renderCard(card, groups) {
        const isRunning = card.state === 'running';
        const isUnhealthy = card.health === 'unhealthy';
        const isDanger = isUnhealthy || card.state === 'dead';
        const dotClass = isDanger ? 'is-danger' : isRunning ? 'is-running' : 'is-stopped';
        const cardClasses = [
            'docker-card',
            !isRunning ? 'is-stopped' : '',
            isUnhealthy ? 'is-unhealthy' : '',
            selectedIds.has(card.identity) ? 'is-selected' : '',
        ].filter(Boolean).join(' ');

        const stateBadgeClass = isRunning ? 'e-badge-success' : card.state === 'dead' ? 'e-badge-danger' : 'e-badge-warning';
        const healthBadge = card.health
            ? `<span class="e-badge ${card.health === 'healthy' ? 'e-badge-success' : card.health === 'unhealthy' ? 'e-badge-danger' : 'e-badge-warning'}">${safe(HEALTH_LABEL[card.health] || card.health)}</span>`
            : '';

        const projectLabel = card.project_source === 'unassigned'
            ? '独立容器（无项目标签）'
            : `${card.project_source === 'compose' ? 'Compose' : 'Swarm'}: ${card.project_name}`;

        const portsHtml = (card.ports && card.ports.length)
            ? `<div class="docker-meta-row"><span class="docker-meta-label">端口</span><div class="docker-ports">${card.ports.slice(0, 6).map(p => `<span class="docker-port-chip">${safe(p)}</span>`).join('')}${card.ports.length > 6 ? `<span class="docker-port-chip">+${card.ports.length - 6}</span>` : ''}</div></div>`
            : '';

        const ann = card.annotation || emptyAnnotation();
        const catLabel = categories()[ann.category] || '未分类';
        const retLabel = ann.retention && ann.retention !== 'unclassified' ? retentions()[ann.retention] : '';
        const annBadges = [
            ann.category !== 'unclassified' ? `<span class="e-badge e-badge-primary">${safe(catLabel)}</span>` : '',
            retLabel ? `<span class="e-badge ${ann.retention === 'must_keep' ? 'docker-protected-badge' : ''}">${safe(retLabel)}</span>` : '',
            ...(ann.tags || []).slice(0, 5).map(tag => `<span class="e-badge">${safe(tag)}</span>`),
            card.one_off ? '<span class="e-badge">一次性任务</span>' : '',
        ].filter(Boolean).join('');

        const groupOptions = [
            `<option value="" ${card.group_id === null ? 'selected' : ''}>未分组</option>`,
            ...groups.map(g => `<option value="${g.id}" ${card.group_id === g.id ? 'selected' : ''}>${safe(g.name)}</option>`),
        ].join('');

        const displayTitle = card.name || card.service || card.id;
        const subTitle = card.service && card.service !== card.name ? `服务组件：${card.service}` : '';

        return `
            <article class="${cardClasses}" data-card-id="${safe(card.identity)}" draggable="true">
                <div class="docker-card-top">
                    <input class="docker-card-check" type="checkbox" data-select-card="${safe(card.identity)}" aria-label="选择容器 ${safe(displayTitle)}" ${selectedIds.has(card.identity) ? 'checked' : ''}>
                    <div class="docker-card-title-block">
                        <div class="docker-card-name-row">
                            <span class="docker-state-dot ${dotClass}" aria-hidden="true"></span>
                            <h3 class="docker-card-name" title="${safe(displayTitle)}">${safe(displayTitle)}</h3>
                        </div>
                        ${subTitle ? `<div class="docker-card-subname">${safe(subTitle)}</div>` : ''}
                    </div>
                    <div class="docker-card-badges">
                        <span class="e-badge ${stateBadgeClass}">${safe(STATE_LABEL[card.state] || card.state)}</span>
                        ${healthBadge}
                    </div>
                </div>

                <div class="docker-card-meta">
                    <div class="docker-meta-row">
                        <span class="docker-meta-label">项目</span>
                        <span class="docker-meta-val" title="${safe(projectLabel)}">${safe(projectLabel)}</span>
                    </div>
                    <div class="docker-meta-row">
                        <span class="docker-meta-label">镜像</span>
                        <span class="docker-meta-val" title="${safe(card.image || '未知')}">${safe(card.image || '未知')}</span>
                    </div>
                    <div class="docker-meta-row">
                        <span class="docker-meta-label">ID</span>
                        <span class="docker-meta-val">${safe(card.id)}</span>
                    </div>
                    ${portsHtml}
                </div>

                ${annBadges ? `<div class="docker-card-annotations">${annBadges}</div>` : ''}
                ${ann.notes ? `<p class="docker-card-notes" title="${safe(ann.notes)}">${safe(ann.notes)}</p>` : ''}

                <div class="docker-card-footer">
                    <select class="e-select docker-card-group-select" data-assign-card="${safe(card.identity)}" aria-label="为容器 ${safe(displayTitle)} 选择分组">
                        ${groupOptions}
                    </select>
                    <button class="e-btn e-btn-outline docker-card-action" type="button" data-annotate-card="${safe(card.identity)}">标记</button>
                </div>
            </article>
        `;
    }

    function renderGroupPills(cards) {
        const running = cards.filter(c => c.state === 'running').length;
        const stopped = cards.length - running;
        const unhealthy = cards.filter(c => c.health === 'unhealthy').length;
        return `
            <span class="docker-pill">共 ${cards.length}</span>
            <span class="docker-pill is-running">运行 ${running}</span>
            ${stopped > 0 ? `<span class="docker-pill is-stopped">停机 ${stopped}</span>` : '<span class="docker-pill">停机 0</span>'}
            ${unhealthy > 0 ? `<span class="docker-pill is-unhealthy">不健康 ${unhealthy}</span>` : ''}
        `;
    }

    function renderCustomView(groups) {
        const sections = [];
        const hasActiveFilter = !!(filters.search || filters.state || filters.category || filters.retention);

        for (const group of groups) {
            if (filters.group && filters.group !== String(group.id)) continue;
            const visible = (group.containers || []).filter(matchFilters);
            if (hasActiveFilter && visible.length === 0) continue;

            const sectionKey = `group:${group.id}`;
            const collapsed = collapsedSections.has(sectionKey);
            sections.push(`
                <section class="docker-group-section ${collapsed ? 'is-collapsed' : ''}" data-section-key="${sectionKey}" data-drop-group="${group.id}" data-color="${safe(group.color || 'indigo')}">
                    <header class="docker-group-header">
                        <div class="docker-group-heading">
                            <button class="docker-collapse-btn" type="button" data-toggle-section="${sectionKey}" aria-label="${collapsed ? '展开' : '收起'}分组 ${safe(group.name)}">
                                <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m5 3 5 5-5 5"/></svg>
                            </button>
                            <span class="docker-group-dot" aria-hidden="true"></span>
                            <div class="docker-group-title-wrap">
                                <div class="docker-group-title-row">
                                    <h2 class="docker-group-title">${safe(group.name)}</h2>
                                    <div class="docker-group-pills">${renderGroupPills(visible)}</div>
                                </div>
                                ${group.description ? `<p class="docker-group-desc">${safe(group.description)}</p>` : ''}
                            </div>
                        </div>
                        <div class="docker-group-actions">
                            ${visible.length ? `<button class="e-btn e-btn-ghost e-btn-sm" type="button" data-select-section="${sectionKey}">全选本组</button>` : ''}
                            <button class="e-btn e-btn-outline e-btn-sm" type="button" data-edit-group="${group.id}">编辑分组</button>
                            <button class="e-btn e-btn-ghost e-btn-sm" type="button" data-delete-group="${group.id}">删除</button>
                        </div>
                    </header>
                    <div class="docker-group-body">
                        ${visible.length
                            ? `<div class="docker-card-grid">${visible.map(card => renderCard(card, groups)).join('')}</div>`
                            : '<div class="docker-group-empty">此分组暂无容器 — 可在下方「未分组」或任意卡片底部下拉框选择归入此分组，也可直接拖拽卡片到此区域。</div>'}
                    </div>
                </section>
            `);
        }

        if (!filters.group || filters.group === '__ungrouped__') {
            const ungroupedVisible = (payload.ungrouped?.containers || []).filter(matchFilters);
            if (!hasActiveFilter || ungroupedVisible.length > 0 || filters.group === '__ungrouped__') {
                const sectionKey = 'group:ungrouped';
                const collapsed = collapsedSections.has(sectionKey);
                sections.push(`
                    <section class="docker-group-section ${collapsed ? 'is-collapsed' : ''}" data-section-key="${sectionKey}" data-drop-group="ungrouped" data-color="slate">
                        <header class="docker-group-header">
                            <div class="docker-group-heading">
                                <button class="docker-collapse-btn" type="button" data-toggle-section="${sectionKey}" aria-label="${collapsed ? '展开' : '收起'}未分组">
                                    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m5 3 5 5-5 5"/></svg>
                                </button>
                                <span class="docker-group-dot" aria-hidden="true"></span>
                                <div class="docker-group-title-wrap">
                                    <div class="docker-group-title-row">
                                        <h2 class="docker-group-title">未分组</h2>
                                        <div class="docker-group-pills">${renderGroupPills(ungroupedVisible)}</div>
                                    </div>
                                    <p class="docker-group-desc">尚未归入自定义分组的容器（可按单卡下拉框归组、勾选多张卡片批量归组，或切到「按 Compose 项目」按整套项目快速归组）。</p>
                                </div>
                            </div>
                            <div class="docker-group-actions">
                                ${ungroupedVisible.length ? `<button class="e-btn e-btn-ghost e-btn-sm" type="button" data-select-section="${sectionKey}">全选本组</button>` : ''}
                            </div>
                        </header>
                        <div class="docker-group-body">
                            ${ungroupedVisible.length
                                ? `<div class="docker-card-grid">${ungroupedVisible.map(card => renderCard(card, groups)).join('')}</div>`
                                : '<div class="docker-group-empty">所有容器都已整理归组，或当前筛选下没有未分组容器。</div>'}
                        </div>
                    </section>
                `);
            }
        }

        return sections.join('') || '<div class="docker-board-empty">没有符合当前筛选条件的容器或分组。</div>';
    }

    function renderComposeView(groups) {
        const sections = [];
        for (const project of payload.projects || []) {
            const visible = (project.containers || []).filter(matchFilters);
            if (!visible.length) continue;

            const sectionKey = `project:${project.key}`;
            const collapsed = collapsedSections.has(sectionKey);
            const isUnassigned = project.source === 'unassigned';
            const title = isUnassigned ? '无项目标签（独立容器）' : project.name;
            const sourceBadge = project.source === 'compose' ? 'Compose' : project.source === 'swarm' ? 'Swarm' : '独立容器';
            const assignedGroup = groups.find(g => g.id === project.group_id);
            const accentColor = assignedGroup ? assignedGroup.color : (isUnassigned ? 'slate' : 'indigo');

            const projectGroupSelect = !isUnassigned ? `
                <select class="e-select docker-project-assign-select" data-assign-project="${safe(project.key)}" aria-label="将整个项目 ${safe(title)} 归入分组">
                    <option value="" ${project.group_id === null ? 'selected' : ''}>整项目归组：未分组</option>
                    ${groups.map(g => `<option value="${g.id}" ${project.group_id === g.id ? 'selected' : ''}>整项目归组：${safe(g.name)}</option>`).join('')}
                </select>
            ` : '';

            sections.push(`
                <section class="docker-group-section ${collapsed ? 'is-collapsed' : ''}" data-section-key="${safe(sectionKey)}" data-color="${safe(accentColor)}">
                    <header class="docker-group-header">
                        <div class="docker-group-heading">
                            <button class="docker-collapse-btn" type="button" data-toggle-section="${safe(sectionKey)}" aria-label="${collapsed ? '展开' : '收起'}项目 ${safe(title)}">
                                <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m5 3 5 5-5 5"/></svg>
                            </button>
                            <span class="docker-group-dot" aria-hidden="true"></span>
                            <div class="docker-group-title-wrap">
                                <div class="docker-group-title-row">
                                    <h2 class="docker-group-title">${safe(title)}</h2>
                                    <span class="e-badge">${safe(sourceBadge)}</span>
                                    <div class="docker-group-pills">${renderGroupPills(visible)}</div>
                                </div>
                                ${project.annotation?.notes ? `<p class="docker-group-desc">${safe(project.annotation.notes)}</p>` : ''}
                            </div>
                        </div>
                        <div class="docker-group-actions">
                            ${projectGroupSelect}
                            <button class="e-btn e-btn-ghost e-btn-sm" type="button" data-select-section="${safe(sectionKey)}">全选本项目</button>
                        </div>
                    </header>
                    <div class="docker-group-body">
                        <div class="docker-card-grid">${visible.map(card => renderCard(card, groups)).join('')}</div>
                    </div>
                </section>
            `);
        }

        return sections.join('') || '<div class="docker-board-empty">没有符合当前筛选条件的容器。</div>';
    }

    function render() {
        if (!payload) return;
        if (groupDialog.open || deleteDialog.open || annotationDialog.open || draggedCardId) return;
        syncFilterDropdowns();
        renderStats();
        updateBatchBar();

        const meta = payload.meta || {};
        const hasSnapshot = !!meta.has_snapshot;
        const ageText = meta.checked_at ? ` · 上次检查 ${new Date(meta.checked_at).toLocaleString('zh-CN', { hour12: false })}` : '';
        const errText = meta.error ? ` · ${meta.error}` : '';
        messageEl.textContent = !hasSnapshot
            ? `尚无可用 Docker 快照${meta.refreshing ? '，后台读取中…' : '，请点击刷新快照'}${errText}`
            : meta.partial
                ? `${payload.scope?.label || 'Hub 本机 Docker'} · 分页读取中（已加载 ${payload.summary?.total ?? 0} 个容器）${ageText}${errText}`
                : `${payload.scope?.label || 'Hub 本机 Docker'} · ${meta.stale || meta.expired || meta.error ? '缓存待更新' : meta.refreshing ? '后台刷新中' : '实时快照'}${ageText}${errText}`;
        messageEl.classList.toggle('is-warning', !!(meta.error || meta.expired || meta.stale));

        refreshBtn.disabled = !!(meta.refreshing || refreshPending);
        refreshBtn.textContent = meta.refreshing ? '后台读取中…' : refreshPending ? '提交中…' : '刷新快照';

        modeButtons.forEach(btn => {
            btn.setAttribute('aria-selected', btn.dataset.viewMode === viewMode ? 'true' : 'false');
        });

        if (!hasSnapshot) {
            boardEl.innerHTML = '<div class="docker-board-empty">正在等待 Docker 清单快照；若读取失败，请点击右上角「刷新快照」。</div>';
            return;
        }

        const groups = payload.groups || [];
        boardEl.innerHTML = viewMode === 'compose' ? renderComposeView(groups) : renderCustomView(groups);
    }

    function schedulePoll(delayMs) {
        clearTimeout(pollTimer);
        if (!document.hidden) {
            pollTimer = setTimeout(loadBoard, delayMs);
        }
    }

    async function loadBoard() {
        if (loading) return;
        loading = true;
        if (!loaded) messageEl.textContent = '正在读取本机 Docker 容器快照…';
        try {
            const response = await fetch('/api/docker/board');
            if (response.redirected) {
                location.href = response.url;
                return;
            }
            if (!response.ok) throw new Error('读取 Docker 看板失败');
            payload = await response.json();
            loaded = true;
            render();
            schedulePoll(payload.meta?.refreshing ? 1500 : payload.meta?.error ? 15000 : 45000);
        } catch (err) {
            messageEl.textContent = payload?.meta?.has_snapshot
                ? '刷新失败，当前展示为缓存快照，稍后自动重试。'
                : '无法读取 Docker 清单，请检查服务状态后重试。';
            messageEl.classList.add('is-warning');
            schedulePoll(15000);
        } finally {
            loading = false;
        }
    }

    async function refreshBoard() {
        if (refreshPending) return;
        refreshPending = true;
        refreshBtn.disabled = true;
        refreshBtn.textContent = '提交中…';
        try {
            const response = await fetch('/api/docker/refresh', {
                method: 'POST',
                headers: { 'X-CSRF-Token': csrfToken },
            });
            if (!response.ok) throw new Error('提交刷新失败');
            payload = await response.json();
            loaded = true;
            render();
            schedulePoll(1500);
        } catch (_) {
            EyesUI.toast('刷新请求失败，请稍后重试', 'error');
        } finally {
            refreshPending = false;
            render();
        }
    }

    function renderColorOptions(selectedColor) {
        const colors = groupColors();
        groupColorOptions.innerHTML = Object.entries(colors).map(([key, label]) => `
            <label class="docker-color-choice">
                <input type="radio" name="color" value="${safe(key)}" ${selectedColor === key ? 'checked' : ''}>
                <span class="docker-color-swatch" style="background:${COLOR_HEX[key] || '#6366f1'}"></span>
                <span>${safe(label)}</span>
            </label>
        `).join('');
    }

    function openGroupDialog(group = null) {
        if (saving) return;
        editingGroupId = group ? group.id : null;
        groupDialogTitle.textContent = group ? `编辑分组：${group.name}` : '新建 Docker 分组';
        groupForm.elements.name.value = group ? group.name : '';
        groupForm.elements.description.value = group ? (group.description || '') : '';
        groupForm.elements.sort_order.value = group ? group.sort_order : 100;
        renderColorOptions(group ? (group.color || 'indigo') : 'indigo');
        groupError.textContent = '';
        groupDialog.showModal();
        groupForm.elements.name.focus();
    }

    async function submitGroupForm(event) {
        event.preventDefault();
        if (saving) return;
        const selectedColor = groupForm.querySelector('input[name="color"]:checked')?.value || 'indigo';
        const body = {
            name: groupForm.elements.name.value.trim(),
            description: groupForm.elements.description.value.trim(),
            color: selectedColor,
            sort_order: Number.parseInt(groupForm.elements.sort_order.value, 10),
        };
        if (!body.name) {
            groupError.textContent = '请输入分组名称';
            return;
        }
        if (Number.isNaN(body.sort_order) || body.sort_order < 0 || body.sort_order > 10000) {
            groupError.textContent = '排序值需为 0–10000 的整数';
            return;
        }
        saving = true;
        groupError.textContent = '';
        const url = editingGroupId ? `/api/docker/groups/${editingGroupId}` : '/api/docker/groups';
        const method = editingGroupId ? 'PUT' : 'POST';
        try {
            const response = await fetch(url, {
                method,
                headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
                body: JSON.stringify(body),
            });
            const next = await response.json();
            if (!response.ok) throw new Error(next.error || '保存分组失败');
            payload = next;
            groupDialog.close();
            render();
            EyesUI.toast(editingGroupId ? '分组已更新' : '分组已创建', 'success');
        } catch (err) {
            groupError.textContent = err.message || '保存失败';
        } finally {
            saving = false;
        }
    }

    function openDeleteDialog(group) {
        if (!group || saving) return;
        deletingGroup = group;
        deleteCopy.textContent = `确定删除分组「${group.name}」吗？此操作仅删除 Eyes 中的分组归类，不会停止或删除任何 Docker 容器；原属于该分组的容器将回到「未分组」。`;
        deleteError.textContent = '';
        deleteDialog.showModal();
    }

    async function confirmDeleteGroup() {
        if (!deletingGroup || saving) return;
        saving = true;
        deleteError.textContent = '';
        try {
            const response = await fetch(`/api/docker/groups/${deletingGroup.id}`, {
                method: 'DELETE',
                headers: { 'X-CSRF-Token': csrfToken },
            });
            const next = await response.json();
            if (!response.ok) throw new Error(next.error || '删除分组失败');
            payload = next;
            deleteDialog.close();
            render();
            EyesUI.toast('分组已删除', 'success');
        } catch (err) {
            deleteError.textContent = err.message || '删除失败';
        } finally {
            saving = false;
            deletingGroup = null;
        }
    }

    async function assignTargets(targets, groupId, options = {}) {
        if (saving) return false;
        const meta = payload?.meta || {};
        if (!meta.has_snapshot || meta.partial || meta.expired || meta.error) {
            EyesUI.toast('请等待完整、可用的容器清单后再调整分组', 'warning');
            return false;
        }
        saving = true;
        try {
            const response = await fetch('/api/docker/assignments', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
                body: JSON.stringify({
                    targets,
                    group_id: groupId,
                    clear_children: options.clearChildren ?? true,
                    clear_mode: options.clearMode ?? false,
                }),
            });
            const next = await response.json();
            if (!response.ok) throw new Error(next.error || '更新分组失败');
            payload = next;
            render();
            if (options.toastMessage) EyesUI.toast(options.toastMessage, 'success');
            return true;
        } catch (err) {
            EyesUI.toast(err.message || '更新分组失败', 'error');
            render();
            return false;
        } finally {
            saving = false;
        }
    }

    /* Container Annotation Editor (reuses /api/container-projects/annotations) */
    function annotationTarget() {
        const scope = annotationForm.elements.scope.value;
        const { project, item } = editingAnnotation;
        if (scope === 'project') {
            return { kind: 'project', key: project.key, record: project.annotation_record };
        }
        if (scope === 'service') {
            return { kind: 'service', key: item.service_key, record: item.annotation_records.service };
        }
        return { kind: 'container', key: item.identity, record: item.annotation_records.container };
    }

    function fillAnnotationForm() {
        const target = annotationTarget();
        const { project, item } = editingAnnotation;
        const inherited = target.kind === 'service' ? project.annotation : item.annotation;
        const data = target.record.metadata || inherited || project.annotation || emptyAnnotation();
        const protectedByParent = target.kind !== 'project' && (
            project.annotation.retention === 'must_keep'
            || (target.kind === 'container' && item.annotation_records.service.metadata?.retention === 'must_keep')
        );
        annotationForm.elements.category.innerHTML = optionsHtml(Object.entries(categories()), data.category);
        annotationForm.elements.retention.innerHTML = optionsHtml(Object.entries(retentions()), protectedByParent ? 'must_keep' : data.retention);
        annotationForm.elements.retention.disabled = protectedByParent;
        annotationForm.elements.tags.value = (data.tags || []).join(', ');
        annotationForm.elements.notes.value = data.notes || '';
        annotationResetBtn.textContent = target.kind === 'project' ? '清除项目标记' : '恢复继承';
        annotationResetBtn.disabled = !target.record.metadata;
        document.getElementById('docker-annotation-inheritance').textContent =
            (protectedByParent ? '上级要求必须保留，此处不能降低。' : '')
            + (target.kind === 'project'
                ? '项目标记会应用到该项目下所有未单独覆盖的容器。'
                : '保存后覆盖上级标记；恢复继承可撤销覆盖。')
            + ' 仅保存在 Eyes，不会执行清理。';
        annotationError.textContent = '';
    }

    function openAnnotationDialog(card) {
        if (!card || saving) return;
        const meta = payload?.meta || {};
        if (!meta.has_snapshot || meta.partial || meta.expired || meta.error) {
            EyesUI.toast('请等待完整、可用的容器清单后再编辑标记', 'warning');
            return;
        }
        const project = findProjectByKey(card.project_key);
        if (!project) return;
        const item = project.containers.find(c => c.identity === card.identity);
        if (!item) return;

        editingAnnotation = structuredClone({ project, item });
        document.getElementById('docker-annotation-help').textContent =
            project.source === 'unassigned' ? item.name : `${project.name} / ${item.name}`;

        const serviceOpt = annotationForm.elements.scope.querySelector('[value="service"]');
        const projectOpt = annotationForm.elements.scope.querySelector('[value="project"]');
        serviceOpt.disabled = !item.service_key;
        projectOpt.disabled = project.source === 'unassigned';
        annotationForm.elements.scope.value = item.service_key ? 'service' : 'container';
        fillAnnotationForm();
        annotationDialog.showModal();
        annotationForm.elements.category.focus();
    }

    async function saveAnnotation(reset = false) {
        if (!editingAnnotation || saving) return;
        const target = annotationTarget();
        const body = { target_type: target.kind, target_key: target.key, revision: target.record.revision };
        if (!reset) {
            body.metadata = {
                category: annotationForm.elements.category.value,
                retention: annotationForm.elements.retention.value,
                tags: annotationForm.elements.tags.value.split(/[,，]/).map(t => t.trim()).filter(Boolean),
                notes: annotationForm.elements.notes.value.trim(),
            };
            if (body.metadata.tags.length > 20 || body.metadata.tags.some(t => t.length > 40)) {
                annotationError.textContent = '标签最多 20 个，每个不超过 40 字。';
                return;
            }
        }
        saving = true;
        annotationError.textContent = '';
        try {
            const response = await fetch('/api/container-projects/annotations', {
                method: reset ? 'DELETE' : 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
                body: JSON.stringify(body),
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.error || '保存标记失败');
            annotationDialog.close();
            EyesUI.toast(reset ? '已恢复默认／继承标记' : '容器标记已保存', 'success');
            await loadBoard();
        } catch (err) {
            annotationError.textContent = err.message || '保存失败';
        } finally {
            saving = false;
        }
    }

    /* Event bindings */
    modeButtons.forEach(btn => {
        btn.addEventListener('click', () => {
            viewMode = btn.dataset.viewMode;
            render();
        });
    });

    searchInput.addEventListener('input', () => {
        filters.search = searchInput.value.trim();
        render();
    });
    stateFilter.addEventListener('change', () => {
        filters.state = stateFilter.value;
        render();
    });
    groupFilter.addEventListener('change', () => {
        filters.group = groupFilter.value;
        render();
    });
    categoryFilter.addEventListener('change', () => {
        filters.category = categoryFilter.value;
        render();
    });
    retentionFilter.addEventListener('change', () => {
        filters.retention = retentionFilter.value;
        render();
    });
    clearFiltersBtn.addEventListener('click', () => {
        filters.search = '';
        filters.state = '';
        filters.group = '';
        filters.category = '';
        filters.retention = '';
        searchInput.value = '';
        stateFilter.value = '';
        render();
    });

    statsEl.addEventListener('click', event => {
        const btn = event.target.closest('[data-stat-action]');
        if (!btn) return;
        const action = btn.dataset.statAction;
        if (action === 'all') {
            filters.state = '';
            filters.group = '';
            stateFilter.value = '';
        } else if (['running', 'inactive', 'unhealthy'].includes(action)) {
            filters.state = filters.state === action ? '' : action;
            stateFilter.value = filters.state;
        } else if (action === 'ungrouped') {
            viewMode = 'custom';
            filters.group = filters.group === '__ungrouped__' ? '' : '__ungrouped__';
        } else if (action === 'custom') {
            viewMode = 'custom';
            filters.group = '';
        }
        render();
    });

    expandAllBtn.addEventListener('click', () => {
        collapsedSections.clear();
        render();
    });
    collapseAllBtn.addEventListener('click', () => {
        boardEl.querySelectorAll('[data-section-key]').forEach(sec => collapsedSections.add(sec.dataset.sectionKey));
        render();
    });

    refreshBtn.addEventListener('click', refreshBoard);
    createGroupBtn.addEventListener('click', () => openGroupDialog(null));
    groupForm.addEventListener('submit', submitGroupForm);
    groupCancelBtn.addEventListener('click', () => { if (!saving) groupDialog.close(); });
    groupDialog.addEventListener('close', () => render());
    deleteCancelBtn.addEventListener('click', () => { if (!saving) deleteDialog.close(); });
    deleteDialog.addEventListener('close', () => render());
    deleteConfirmBtn.addEventListener('click', confirmDeleteGroup);

    annotationForm.elements.scope.addEventListener('change', fillAnnotationForm);
    annotationForm.addEventListener('submit', event => { event.preventDefault(); saveAnnotation(false); });
    annotationResetBtn.addEventListener('click', () => saveAnnotation(true));
    annotationCancelBtn.addEventListener('click', () => { if (!saving) annotationDialog.close(); });
    annotationDialog.addEventListener('close', () => render());

    batchSelectVisibleBtn.addEventListener('click', () => {
        boardEl.querySelectorAll('[data-select-card]').forEach(cb => selectedIds.add(cb.dataset.selectCard));
        render();
    });
    batchClearBtn.addEventListener('click', () => {
        selectedIds.clear();
        render();
    });
    batchApplyBtn.addEventListener('click', async () => {
        const val = batchGroupSelect.value;
        const targetGroupId = val === '__ungrouped__' || !val ? null : Number.parseInt(val, 10);
        const targets = [...selectedIds].map(id => findCardById(id)).filter(Boolean).map(cardTarget);
        if (!targets.length) return;
        const ok = await assignTargets(targets, targetGroupId, {
            toastMessage: targetGroupId ? `已将 ${targets.length} 个容器归入目标分组` : `已将 ${targets.length} 个容器移出到未分组`,
        });
        if (ok) {
            selectedIds.clear();
            render();
        }
    });

    boardEl.addEventListener('click', event => {
        const toggleBtn = event.target.closest('[data-toggle-section]');
        if (toggleBtn) {
            const key = toggleBtn.dataset.toggleSection;
            if (collapsedSections.has(key)) collapsedSections.delete(key);
            else collapsedSections.add(key);
            render();
            return;
        }
        const selectSectionBtn = event.target.closest('[data-select-section]');
        if (selectSectionBtn) {
            const section = selectSectionBtn.closest('[data-section-key]');
            const checkboxes = [...section.querySelectorAll('[data-select-card]')];
            const allSelected = checkboxes.every(cb => selectedIds.has(cb.dataset.selectCard));
            checkboxes.forEach(cb => {
                if (allSelected) selectedIds.delete(cb.dataset.selectCard);
                else selectedIds.add(cb.dataset.selectCard);
            });
            render();
            return;
        }
        const editGroupBtn = event.target.closest('[data-edit-group]');
        if (editGroupBtn) {
            const gid = Number.parseInt(editGroupBtn.dataset.editGroup, 10);
            const group = (payload?.groups || []).find(g => g.id === gid);
            if (group) openGroupDialog(group);
            return;
        }
        const deleteGroupBtn = event.target.closest('[data-delete-group]');
        if (deleteGroupBtn) {
            const gid = Number.parseInt(deleteGroupBtn.dataset.deleteGroup, 10);
            const group = (payload?.groups || []).find(g => g.id === gid);
            if (group) openDeleteDialog(group);
            return;
        }
        const annotateBtn = event.target.closest('[data-annotate-card]');
        if (annotateBtn) {
            const card = findCardById(annotateBtn.dataset.annotateCard);
            if (card) openAnnotationDialog(card);
        }
    });

    boardEl.addEventListener('change', event => {
        const checkbox = event.target.closest('[data-select-card]');
        if (checkbox) {
            if (checkbox.checked) selectedIds.add(checkbox.dataset.selectCard);
            else selectedIds.delete(checkbox.dataset.selectCard);
            checkbox.closest('.docker-card')?.classList.toggle('is-selected', checkbox.checked);
            updateBatchBar();
            return;
        }
        const cardSelect = event.target.closest('[data-assign-card]');
        if (cardSelect) {
            const card = findCardById(cardSelect.dataset.assignCard);
            if (!card) return;
            const rawVal = cardSelect.value;
            const groupId = rawVal ? Number.parseInt(rawVal, 10) : null;
            assignTargets([cardTarget(card)], groupId, {
                toastMessage: groupId ? '已更新容器分组' : '已移至未分组',
            });
            return;
        }
        const projectSelect = event.target.closest('[data-assign-project]');
        if (projectSelect) {
            const projectKey = projectSelect.dataset.assignProject;
            const rawVal = projectSelect.value;
            const groupId = rawVal ? Number.parseInt(rawVal, 10) : null;
            assignTargets([{ target_type: 'project', target_key: projectKey }], groupId, {
                clearChildren: true,
                toastMessage: groupId ? '已将整个项目归入分组' : '已清除项目分组',
            });
        }
    });

    /* Drag & drop card between custom groups */
    boardEl.addEventListener('dragstart', event => {
        const cardEl = event.target.closest('.docker-card[data-card-id]');
        if (!cardEl) return;
        draggedCardId = cardEl.dataset.cardId;
        cardEl.classList.add('is-dragging');
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', draggedCardId);
    });
    boardEl.addEventListener('dragend', event => {
        draggedCardId = null;
        boardEl.querySelectorAll('.is-dragging, .is-drag-over').forEach(el => {
            el.classList.remove('is-dragging', 'is-drag-over');
        });
    });
    boardEl.addEventListener('dragover', event => {
        if (!draggedCardId) return;
        const section = event.target.closest('[data-drop-group]');
        if (!section) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
        boardEl.querySelectorAll('.is-drag-over').forEach(el => {
            if (el !== section) el.classList.remove('is-drag-over');
        });
        section.classList.add('is-drag-over');
    });
    boardEl.addEventListener('dragleave', event => {
        const section = event.target.closest('[data-drop-group]');
        if (section && !section.contains(event.relatedTarget)) {
            section.classList.remove('is-drag-over');
        }
    });
    boardEl.addEventListener('drop', event => {
        const section = event.target.closest('[data-drop-group]');
        if (!section || !draggedCardId) return;
        event.preventDefault();
        section.classList.remove('is-drag-over');
        const card = findCardById(draggedCardId);
        draggedCardId = null;
        if (!card) return;
        const dropVal = section.dataset.dropGroup;
        const groupId = dropVal === 'ungrouped' ? null : Number.parseInt(dropVal, 10);
        if (card.group_id === groupId) return;
        assignTargets([cardTarget(card)], groupId, {
            toastMessage: groupId ? '已拖入分组' : '已拖入未分组',
        });
    });

    document.addEventListener('visibilitychange', () => {
        if (document.hidden) clearTimeout(pollTimer);
        else loadBoard();
    });

    loadBoard();
})();
