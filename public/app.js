(() => {
  const state = window.__INITIAL_STATE__ || { tasks: [], candidates: [], groups: [], facetCounts: [], settings: {} };
  let currentPath = window.location.pathname;
  let toastTimer;
  let aiHistory = [];
  let settingsDraftDirty = false;

  const statusLabel = { todo: '待处理', in_progress: '处理中', done: '已完成', closed: '已关闭' };
  const policyLabel = { unset: '未设置', collect: '只收集', speak: '可出声' };
  const candidateTimeRank = { '今天 16:42': 4, '今天 11:08': 3, '昨天 19:26': 2, '周一 09:18': 1 };
  const navItems = [
    { path: '/', label: '今日' },
    { path: '/important', label: '重要' },
    { path: '/facets', label: '分面' },
    { path: '/settings', label: '设置' }
  ];

  const $ = (selector, root = document) => root.querySelector(selector);
  const escapeHTML = (value = '') => String(value).replace(/[&<>'"]/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[char]));
  const dateKey = date => {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
  };
  const todayLabel = () => {
    const date = new Date();
    const weekday = new Intl.DateTimeFormat('zh-CN', { weekday: 'short' }).format(date);
    return `今日 · ${date.getMonth() + 1}月${date.getDate()}日 · ${weekday}`;
  };
  const dateToDue = value => {
    if (!value) return { due: 'today', dueLabel: '今天' };
    const today = new Date();
    const tomorrow = new Date(today);
    tomorrow.setDate(today.getDate() + 1);
    if (value === dateKey(today)) return { due: 'today', dueLabel: '今天' };
    if (value === dateKey(tomorrow)) return { due: 'tomorrow', dueLabel: '明天' };
    return { due: value, dueLabel: value.replace(/^(\d{4})-(\d{2})-(\d{2})$/, '$2 月 $3 日') };
  };
  const showToast = (message, error = false) => {
    const toast = $('#toast');
    toast.innerHTML = `<div class="toast-message${error ? ' error' : ''}">${escapeHTML(message)}</div>`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.innerHTML = ''; }, 2800);
  };
  const unreadCount = () => state.candidates.filter(item => item.unread).length;
  const todayCount = () => state.tasks.filter(task => task.due === 'today' && task.status !== 'done' && task.status !== 'closed').length;
  const overdueCount = () => state.tasks.filter(task => task.due.startsWith('overdue') && task.status !== 'done' && task.status !== 'closed').length;
  const hitGroupCount = () => state.groups.filter(group => group.hits > 0).length;

  const hero = (kind, metric, note) => `<section class="hero-band hero-${kind}" aria-label="页面摘要"><div class="hero-copy"><strong>${escapeHTML(metric)}</strong><span>${escapeHTML(note)}</span></div></section>`;
  const taskPriority = task => task.due.startsWith('overdue') ? 0 : task.due === 'today' ? 1 : 2;
  const sortTasks = tasks => [...tasks].sort((a, b) => taskPriority(a) - taskPriority(b) || String(a.dueLabel).localeCompare(String(b.dueLabel), 'zh-CN'));
  const questions = ['今天先做什么', '这周我答应了什么', '哪个群该安静了'];
  const answerFor = question => {
    const candidates = [...state.candidates].sort((a, b) => (candidateTimeRank[b.time] || 0) - (candidateTimeRank[a.time] || 0));
    const evidence = candidates.slice(0, 3).map(candidate => ({
      group: candidate.group,
      time: candidate.time,
      quote: candidate.quote.replace(/[“”]/g, ''),
      candidateId: candidate.id
    }));
    const normalized = question.trim();
    const kind = normalized === '今天先做什么' || /今天|逾期|先做/.test(normalized) ? 'today'
      : normalized === '这周我答应了什么' || /这周|答应|承诺|重要/.test(normalized) ? 'week'
        : normalized === '哪个群该安静了' || /群|安静|提醒/.test(normalized) ? 'groups' : 'unknown';
    if (kind === 'unknown') return { state: 'unable', conclusion: '这个问题我现在还答不了，可以试试下面三个', evidence: [] };
    if (!evidence.length) return { state: 'unable', conclusion: '这个问题我现在还答不了，可以试试下面三个', evidence: [] };
    const conclusion = kind === 'today'
      ? `先处理 ${overdueCount() ? `${overdueCount()} 件逾期任务` : `${todayCount()} 件今天到期任务`}`
      : kind === 'week'
        ? `本周有 ${state.summary?.importantCandidates ?? state.candidates.filter(item => item.important).length} 条候选已标重要`
        : `${hitGroupCount()} 个群有命中，先检查提醒策略`;
    return { state: 'answered', conclusion, evidence };
  };
  const aiAnswerMarkup = answer => {
    if (answer.state === 'loading') return '<div class="ai-loading" role="status" aria-label="正在整理依据"><i></i><i></i><i></i></div>';
    if (answer.state === 'unable') return `<div class="ai-unable"><strong>${escapeHTML(answer.conclusion)}</strong><p>我只处理任务、承诺和群提醒这三类问题。</p></div>`;
    return `<div class="ai-conclusion"><strong>${escapeHTML(answer.conclusion)}</strong><div class="ai-evidence">${answer.evidence.slice(0, 3).map(item => `<button class="ai-evidence-row" type="button" data-source-candidate="${escapeHTML(item.candidateId)}"><span><b>${escapeHTML(item.group)} · ${escapeHTML(item.time)}</b><span>${escapeHTML(item.quote)}</span></span><span class="ai-arrow" aria-hidden="true">→</span></button>`).join('')}</div><small>依据 ${answer.evidence.length} 条 · 点开看原话</small></div>`;
  };
  const aiThreadMarkup = () => {
    if (!aiHistory.length) return `<div class="ai-empty"><strong>把零散信息变成下一步</strong><p>我会根据任务、承诺和群提醒回答。</p><p>每条回答都显示对应的原话依据。</p></div>`;
    return aiHistory.map(item => `<article class="ai-thread-item"><p class="ai-question-text">${escapeHTML(item.question)}</p>${aiAnswerMarkup(item.answer)}</article>`).join('');
  };
  const scrollAI = () => { const thread = $('[data-ai-thread]'); if (thread) thread.scrollTop = thread.scrollHeight; };
  const appendAIQuestion = question => {
    aiHistory.push({ question, answer: { state: 'loading' } });
    renderAIPanel();
    setTimeout(() => {
      const item = aiHistory[aiHistory.length - 1];
      if (!item || item.answer.state !== 'loading') return;
      item.answer = answerFor(question);
      renderAIPanel();
    }, 220);
  };
  const renderAIPanel = () => {
    const panel = $('.ai-panel');
    if (!panel) return;
    const thread = $('[data-ai-thread]');
    if (thread) thread.innerHTML = aiThreadMarkup();
    scrollAI();
  };
  const openAIPanel = () => {
    $('#sheet-root').innerHTML = `<div class="ai-backdrop" data-close-ai><section class="ai-panel" role="dialog" aria-modal="true" aria-label="问一句"><div class="ai-panel-handle"></div><div class="ai-panel-top"><strong>今天 · ${todayCount()} 件任务 · ${state.candidates.length} 条候选</strong><button class="ai-new" type="button" data-new-ai>新对话</button></div><div class="ai-questions">${questions.map(question => `<button type="button" class="ai-question" data-ai-question="${question}">${question}</button>`).join('')}</div><div class="ai-thread" data-ai-thread>${aiThreadMarkup()}</div><form class="ai-input-row" data-ai-form><input name="question" placeholder="直接说，比如“明天交表”" aria-label="输入问题"><button type="submit" aria-label="发送">→</button></form></section></div>`;
    scrollAI();
  };
  async function request(url, options = {}) {
    const response = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...options });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.error || '网络错误');
    return body;
  }

  async function write(button, requestFactory, onSuccess) {
    if (!button || button.disabled) return;
    button.disabled = true;
    button.classList.add('is-pending');
    try {
      const data = await requestFactory();
      onSuccess(data);
      showToast('已保存');
      render();
    } catch (error) {
      button.disabled = false;
      button.classList.remove('is-pending');
      showToast('没保存，重试', true);
    }
  }

  function nav() {
    return `<nav class="bottom-nav" aria-label="主导航"><div class="bottom-nav-inner">${navItems.map(item => `
      <button class="nav-item${currentPath === item.path ? ' active' : ''}" data-nav="${item.path}" aria-current="${currentPath === item.path ? 'page' : 'false'}">
        <span>${item.label}</span>${item.path === '/important' && unreadCount() ? `<span class="nav-badge">${unreadCount()}</span>` : ''}
      </button>`).join('')}</div></nav>`;
  }

  function shell(content, quickAdd = false) {
    return `<div class="app-shell"><main class="page">${content}</main>${quickAdd ? quickAddForm() : ''}<button class="ai-launch" type="button" data-open-ai>问一句</button>${nav()}</div>`;
  }

  function quickAddForm() {
    return `<form class="quick-add" id="quick-add-form"><input name="title" autocomplete="off" maxlength="80" placeholder="+ 新任务" aria-label="新任务标题"><input class="quick-date" type="date" name="dueDate" aria-label="截止日，可留空"><button type="submit">添加</button></form>`;
  }

  function pageHeader(kind, title, lede, metric, note) {
    return `${hero(kind, metric, note)}<header class="page-header"><div><h1>${title}</h1>${lede ? `<p class="page-lede">${lede}</p>` : ''}</div></header>`;
  }

  function taskRow(task, primary = false) {
    const isDone = task.status === 'done' || task.status === 'closed';
    const dueClass = task.due.startsWith('overdue') ? ' overdue' : '';
    return `<article class="task-row${isDone ? ' is-done' : ''}${primary ? ' task-row-primary' : ''}" data-task-id="${task.id}">
      <button class="status-dot ${task.status}" data-status-task="${task.id}" aria-label="${escapeHTML(statusLabel[task.status])}，点击切换状态" title="点击切换状态"><span class="status-dot-mark" aria-hidden="true"></span><span class="status-dot-label">${escapeHTML(statusLabel[task.status])}</span></button>
      <div class="task-content"><div class="task-title">${escapeHTML(task.title)}</div><div class="task-meta"><div class="task-meta-line"><span class="${dueClass.trim()}">${escapeHTML(task.dueLabel)}</span><span>${escapeHTML(statusLabel[task.status])}</span>${primary ? `<span>${task.muted ? '已静音' : '未静音'}</span>` : ''}</div>${primary ? `<div class="task-meta-line"><span class="${task.important ? 'important' : ''}">${task.important ? '重要' : '普通'}</span><button class="source-link" type="button" data-source-task="${escapeHTML(task.id)}">来源：${escapeHTML(task.source)}</button></div>` : ''}</div></div>
      <div class="task-actions"><button class="complete-btn" data-complete-task="${task.id}" ${isDone ? 'disabled' : ''}>${isDone ? '完成' : '完成'}</button><button class="task-menu" data-task-menu="${escapeHTML(task.id)}" aria-label="更多操作">…</button></div>
    </article>`;
  }

  function renderToday() {
    const actionable = sortTasks(state.tasks.filter(task => (task.due === 'today' || task.due.startsWith('overdue')) && task.status !== 'closed'));
    const primary = actionable[0];
    const secondary = actionable.slice(1);
    const todayNotice = todayCount() === 0 ? '<p class="notice">今天没有到期任务；当前列表只显示逾期或今天到期的任务。</p>' : '';
    const overdueNotice = overdueCount() === 0 ? '<p class="notice">当前没有逾期任务。</p>' : '<p class="notice">逾期任务会留在这里，直到状态改成已完成或已关闭。</p>';
    return shell(`${pageHeader('today', `今天先处理最紧要的一件事。`, `逾期和今天到期的任务排在前面。`, todayCount(), `${todayLabel()} · ${overdueCount()} 件已逾期`)}
      <section><div class="section-head"><h2>任务</h2><small>共 ${actionable.length} 条</small></div>${primary ? `<div class="primary-card">${taskRow(primary, true)}</div>` : `<div class="empty-state"><strong>今天没有到期任务</strong>把下一件事写进底部输入框，日期可以留空。</div>`}${secondary.length ? `<div class="secondary-group"><div class="secondary-group-head"><span>其余 ${secondary.length} 条</span><button type="button" data-toggle-group="today-secondary">展开</button></div><div class="secondary-items" data-group-content="today-secondary">${secondary.map(taskRow).join('')}</div></div>` : ''}</section>
      ${todayNotice}${overdueNotice}`, true);
  }

  function candidateCard(candidate, primary = false) {
    const cardClass = candidate.relevant === false ? ' is-muted-card' : '';
    const footerStatus = candidate.converted ? '<span class="converted-badge">已转成任务</span>' : candidate.expired ? '<span class="expired-badge">已失效</span>' : '<span class="fresh-badge">仍有效</span>';
    return `<article class="candidate-card${cardClass}${primary ? ' candidate-card-primary' : ''}" data-candidate-id="${candidate.id}">
      <div class="candidate-topline"><strong>${escapeHTML(candidate.group)}</strong><span>${escapeHTML(candidate.time)}</span></div>
      <div class="trigger">触发：${escapeHTML(candidate.trigger)}</div>
      <button class="quote source-link" type="button" data-source-candidate="${escapeHTML(candidate.id)}">${escapeHTML(candidate.quote)}</button>
      <div class="candidate-foot">${footerStatus}<div class="candidate-actions"><button class="chip-btn primary" data-candidate-action="convert_task" data-candidate-id="${candidate.id}" ${candidate.converted ? 'disabled' : ''}>转任务</button><button class="chip-btn secondary" data-candidate-action="important" data-candidate-id="${candidate.id}" ${candidate.important ? 'disabled' : ''}>重要</button><button class="chip-btn text" data-candidate-action="irrelevant" data-candidate-id="${candidate.id}" ${candidate.relevant === false ? 'disabled' : ''}>无关</button></div></div>
    </article>`;
  }

  function renderImportant() {
    const candidates = [...state.candidates].sort((a, b) => (candidateTimeRank[b.time] || 0) - (candidateTimeRank[a.time] || 0));
    const importantTotal = state.summary?.importantCandidates ?? state.candidates.filter(item => item.important).length;
    const weeklyTotal = state.summary?.weeklyCandidates ?? state.candidates.length;
    const primary = candidates[0];
    const secondary = candidates.slice(1);
    return shell(`${pageHeader('important', '先看这些，再决定要不要处理。', '按时间排好，原话和来源都保留。', weeklyTotal, `本周 · 已标重要 ${importantTotal}`)}
      <section><div class="section-head"><h2>候选消息</h2><small>${unreadCount() ? `${unreadCount()} 条未读` : '已看完这一批'}</small></div>${primary ? `<div class="primary-card">${candidateCard(primary, true)}</div>` : `<div class="empty-state"><strong>这周没有候选消息</strong>这个列表会在有点名、订单、名单或截止命中时出现。</div>`}${secondary.length ? `<div class="secondary-group"><div class="secondary-group-head"><span>其余 ${secondary.length} 条</span><button type="button" data-toggle-group="candidate-secondary">展开</button></div><div class="secondary-items" data-group-content="candidate-secondary">${secondary.map(candidateCard).join('')}</div></div>` : ''}</section>`, false);
  }

  function renderFacets() {
    return shell(`${pageHeader('facets', '让群安静，也让命中可见。', '群只允许三态：未设置、只收集、可出声。点击一行设置。', hitGroupCount(), `共 ${state.groups.length} 个群`)}
      <section><div class="section-head"><h2>群提醒</h2><small>点击进入三态设置</small></div><div class="group-list">${state.groups.map(group => `<button class="group-row" data-group-id="${group.id}"><div class="group-row-main"><span class="group-name">${escapeHTML(group.name)}</span><span class="group-hit">${group.hits} 次命中</span></div><div class="group-row-sub"><span>${group.lastHit ? `最近：${escapeHTML(group.lastHit)}` : '这个群没有需要提醒的消息'}</span><span class="policy-pill ${group.policy}">${policyLabel[group.policy]}</span></div></button>`).join('')}</div></section>
      <section><div class="section-head"><h2>分面计数</h2><small>只显示数量，点进去看条目</small></div><div class="facet-list">${state.facetCounts.map(item => `<button class="facet-row" data-facet-id="${item.id}"><span class="facet-count">${item.count}</span><span class="facet-label">${escapeHTML(item.label)}</span><span class="facet-note">${escapeHTML(item.note)}</span></button>`).join('')}</div></section>
      <p class="notice">分面是查看入口，不会改变来源消息，也不会替你向群里发消息。</p>`, false);
  }

  function renderSettings() {
    const s = state.settings;
    return shell(`${pageHeader('settings', '把提醒调成你的节奏。', '这些设置只影响收集与提醒，不会改变原始消息。', s.quietStart, `到 ${s.quietEnd}`)}
      <div class="settings-list">
        <form class="setting-card" id="settings-form"><div class="setting-heading"><strong>静默时段</strong><small>默认 23:00–08:00</small></div><div class="field-row"><label for="quiet-start">从</label><input id="quiet-start" type="time" name="quietStart" value="${escapeHTML(s.quietStart)}"><label for="quiet-end">到</label><input id="quiet-end" type="time" name="quietEnd" value="${escapeHTML(s.quietEnd)}"></div><div class="field-row field-row-spaced"><label for="retry-count">失败重试次数</label><input id="retry-count" class="retry-input" type="number" min="0" max="9" name="retryCount" value="${Number(s.retryCount)}"></div></form>
        <div class="setting-card session-card"><span class="session-mark"></span><div><div class="setting-heading"><strong>Access 会话</strong><small>由 Cloudflare Access 管理</small></div><p>${escapeHTML(s.accessHint)}</p></div></div>
        <div class="setting-card"><div class="setting-heading"><strong>导出日历</strong><small>只导出任务，不发送消息</small></div><button class="ics-btn" data-export-ics>导出本周任务 .ICS</button></div>
        <div class="setting-card"><div class="setting-heading"><strong>本周不用提醒的群</strong><small>仅静默提醒，不删除命中</small></div><div class="quiet-group-list">${state.groups.map(group => `<label class="quiet-group"><input type="checkbox" data-quiet-group="${escapeHTML(group.name)}" ${s.quietGroups.includes(group.name) ? 'checked' : ''}>${escapeHTML(group.name)}</label>`).join('')}</div></div>
      </div><div class="settings-save-bar${settingsDraftDirty ? ' is-visible' : ''}" data-settings-save-bar><span>有未保存的设置</span><button type="button" data-save-settings>保存设置</button></div>`, false);
  }

  function render() {
    if (!['/', '/important', '/facets', '/settings'].includes(currentPath)) currentPath = '/';
    const app = $('#app');
    app.innerHTML = currentPath === '/' ? renderToday() : currentPath === '/important' ? renderImportant() : currentPath === '/facets' ? renderFacets() : renderSettings();
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  function navigate(path) {
    if (path === currentPath) return;
    history.pushState({}, '', path);
    currentPath = path;
    render();
  }

  function openSheet(content) {
    $('#sheet-root').innerHTML = `<div class="sheet-backdrop" data-close-sheet><section class="sheet" role="dialog" aria-modal="true">${content}</section></div>`;
  }

  function openPolicySheet(group) {
    openSheet(`<div class="sheet-handle"></div><h2>${escapeHTML(group.name)}</h2><p>只保留三个单选状态。当前命中：${escapeHTML(group.lastHit || '这个群没有需要提醒的消息')}</p><div>${Object.entries(policyLabel).map(([value, label]) => `<label class="sheet-option"><input type="radio" name="group-policy" value="${value}" ${group.policy === value ? 'checked' : ''} data-policy-group="${group.id}"><span>${label}</span></label>`).join('')}</div><button class="sheet-close" data-close-sheet>关闭</button>`);
  }

  function openTaskSheet(task) {
    openSheet(`<div class="sheet-handle"></div><h2>处理这件事</h2><p>${escapeHTML(task.title)} · 当前：${statusLabel[task.status]}</p><button class="sheet-option" data-sheet-mute="${task.id}"><span>${task.muted ? '取消静音' : '静音这个任务'}</span></button><button class="sheet-option" data-sheet-reschedule="${task.id}"><span>改期到明天</span></button><button class="sheet-close" data-close-sheet>取消</button>`);
  }
  function openSourceSheet(item) {
    openSheet(`<div class="sheet-handle"></div><h2>原话来源</h2><div class="source-detail"><strong>${escapeHTML(item.group || item.source || '未注明来源')}</strong><span>${escapeHTML(item.time || '时间未注明')}</span><p>${escapeHTML((item.quote || '').replace(/[“”]/g, ''))}</p></div><button class="sheet-close" data-close-sheet>关闭</button>`);
  }

  function openFacetSheet(facet) {
    const examples = {
      daily: ['洗衣取件 · 今天 19:00', '预约牙医 · 周四'],
      interest: ['周末展览 · 本周六', '待读文章 2 篇'],
      work: ['确认供应商合同 · 今天 18:00', '本周名单 · 今天 20:00', '上海展会订单 · 逾期 2 天'],
      trying: ['新群提醒策略 · 观察中', '午后专注时段 · 观察中']
    };
    openSheet(`<div class="sheet-handle"></div><h2>${escapeHTML(facet.label)}</h2><p>${escapeHTML(facet.note)} · ${facet.count} 条条目</p><div>${(examples[facet.id] || []).map(item => `<div class="sheet-option"><span>${escapeHTML(item)}</span></div>`).join('')}</div><button class="sheet-close" data-close-sheet>关闭</button>`);
  }

  function updateTaskLocal(data) {
    const index = state.tasks.findIndex(task => task.id === data.id);
    if (index > -1) state.tasks[index] = data;
  }

  document.addEventListener('click', event => {
    const openAI = event.target.closest('[data-open-ai]');
    if (openAI) return openAIPanel();

    const closeAI = event.target.closest('[data-close-ai]');
    if (closeAI && event.target === closeAI) {
      $('#sheet-root').innerHTML = '';
      return;
    }
    const newAI = event.target.closest('[data-new-ai]');
    if (newAI) { aiHistory = []; renderAIPanel(); return; }
    const aiQuestion = event.target.closest('[data-ai-question]');
    if (aiQuestion) { appendAIQuestion(aiQuestion.dataset.aiQuestion); return; }

    const toggleGroup = event.target.closest('[data-toggle-group]');
    if (toggleGroup) {
      const content = document.querySelector(`[data-group-content="${toggleGroup.dataset.toggleGroup}"]`);
      if (content) {
        const isOpen = content.classList.toggle('is-open');
        toggleGroup.textContent = isOpen ? '收起' : '展开';
      }
      return;
    }

    const saveSettings = event.target.closest('[data-save-settings]');
    if (saveSettings) {
      const form = $('#settings-form');
      const data = Object.fromEntries(new FormData(form).entries());
      data.retryCount = Number(data.retryCount || 0);
      data.quietGroups = [...document.querySelectorAll('[data-quiet-group]:checked')].map(input => input.dataset.quietGroup);
      return write(saveSettings, () => request('/api/settings', { method: 'PATCH', body: JSON.stringify(data) }), result => { Object.assign(state.settings, result); settingsDraftDirty = false; });
    }

    const navButton = event.target.closest('[data-nav]');
    if (navButton) return navigate(navButton.dataset.nav);

    const groupRow = event.target.closest('[data-group-id]');
    if (groupRow) {
      const group = state.groups.find(item => item.id === groupRow.dataset.groupId);
      if (group) openPolicySheet(group);
      return;
    }

    const statusButton = event.target.closest('[data-status-task]');
    if (statusButton) {
      const task = state.tasks.find(item => item.id === statusButton.dataset.statusTask);
      if (!task) return;
      const order = ['todo', 'in_progress', 'done', 'closed'];
      const nextStatus = order[(order.indexOf(task.status) + 1) % order.length];
      return write(statusButton, () => request(`/api/tasks/${task.id}/status`, { method: 'PATCH', body: JSON.stringify({ status: nextStatus }) }), updateTaskLocal);
    }

    const taskMenu = event.target.closest('[data-task-menu]');
    if (taskMenu) {
      const task = state.tasks.find(item => item.id === taskMenu.dataset.taskMenu);
      if (task) openTaskSheet(task);
      return;
    }
    const sourceTask = event.target.closest('[data-source-task]');
    if (sourceTask) {
      const task = state.tasks.find(item => item.id === sourceTask.dataset.sourceTask);
      if (task) openSourceSheet({ group: task.source, time: task.dueLabel, quote: task.title, source: task.source });
      return;
    }
    const sourceCandidate = event.target.closest('[data-source-candidate]');
    if (sourceCandidate) {
      const candidate = state.candidates.find(item => item.id === sourceCandidate.dataset.sourceCandidate);
      if (candidate) openSourceSheet(candidate);
      return;
    }

    const completeButton = event.target.closest('[data-complete-task]');
    if (completeButton) {
      const task = state.tasks.find(item => item.id === completeButton.dataset.completeTask);
      if (!task) return;
      return write(completeButton, () => request(`/api/tasks/${task.id}/status`, { method: 'PATCH', body: JSON.stringify({ status: 'done' }) }), updateTaskLocal);
    }

    const candidateButton = event.target.closest('[data-candidate-action]');
    if (candidateButton) {
      const candidate = state.candidates.find(item => item.id === candidateButton.dataset.candidateId);
      if (!candidate) return;
      const action = candidateButton.dataset.candidateAction;
      const wasImportant = candidate.important;
      return write(candidateButton, () => request(`/api/candidates/${candidate.id}/action`, { method: 'POST', body: JSON.stringify({ action }) }), data => {
        Object.assign(candidate, data);
        if (action === 'important' && !wasImportant) state.summary.importantCandidates += 1;
        if (action === 'irrelevant' && wasImportant) state.summary.importantCandidates = Math.max(0, state.summary.importantCandidates - 1);
        if (action === 'convert_task') state.tasks.unshift({ id: `local-${Date.now()}`, title: candidate.quote.replace(/[“”]/g, '').slice(0, 36), due: 'today', dueLabel: '今天', status: 'todo', muted: false, important: true, source: '系统推出的' });
      });
    }

    const close = event.target.closest('[data-close-sheet]');
    if (close && (event.target === close || event.target.closest('.sheet-close'))) $('#sheet-root').innerHTML = '';

    const mute = event.target.closest('[data-sheet-mute]');
    if (mute) {
      const task = state.tasks.find(item => item.id === mute.dataset.sheetMute);
      if (!task) return;
      return write(mute, () => request(`/api/tasks/${task.id}/mute`, { method: 'PATCH', body: JSON.stringify({ muted: !task.muted }) }), data => { updateTaskLocal(data); $('#sheet-root').innerHTML = ''; });
    }

    const reschedule = event.target.closest('[data-sheet-reschedule]');
    if (reschedule) {
      const task = state.tasks.find(item => item.id === reschedule.dataset.sheetReschedule);
      if (!task) return;
      return write(reschedule, () => request(`/api/tasks/${task.id}/due`, { method: 'PATCH', body: JSON.stringify({ due: 'tomorrow', dueLabel: '明天' }) }), data => { updateTaskLocal(data); $('#sheet-root').innerHTML = ''; });
    }

    const facet = event.target.closest('[data-facet-id]');
    if (facet) {
      const item = state.facetCounts.find(entry => entry.id === facet.dataset.facetId);
      if (item) openFacetSheet(item);
    }

    const saveQuietGroups = event.target.closest('[data-save-quiet-groups]');
    if (saveQuietGroups) {
      const quietGroups = [...document.querySelectorAll('[data-quiet-group]:checked')].map(input => input.dataset.quietGroup);
      return write(saveQuietGroups, () => request('/api/settings', { method: 'PATCH', body: JSON.stringify({ quietGroups }) }), result => { Object.assign(state.settings, result); });
    }

    if (event.target.closest('[data-export-ics]')) {
      const lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Fortuna//Ross Self//CN'];
      state.tasks.filter(task => task.status !== 'closed').forEach(task => lines.push('BEGIN:VEVENT', `UID:${task.id}@fortuna`, `SUMMARY:${task.title.replace(/[,;\\]/g, '')}`, `DTSTART;VALUE=DATE:${dateKey(new Date()).replace(/-/g, '')}`, 'END:VEVENT'));
      lines.push('END:VCALENDAR');
      const link = document.createElement('a'); link.href = URL.createObjectURL(new Blob([lines.join('\\r\\n')], { type: 'text/calendar' })); link.download = 'fortuna-this-week.ics'; link.click(); URL.revokeObjectURL(link.href); showToast('日历文件已导出');
    }
  });

  document.addEventListener('change', event => {
    if (event.target.closest('#settings-form') || event.target.closest('[data-quiet-group]')) {
      settingsDraftDirty = true;
      const bar = $('[data-settings-save-bar]');
      if (bar) bar.classList.add('is-visible');
    }

    const policy = event.target.closest('[data-policy-group]');
    if (policy) {
      const group = state.groups.find(item => item.id === policy.dataset.policyGroup);
      return write(policy, () => request(`/api/groups/${group.id}/policy`, { method: 'PATCH', body: JSON.stringify({ policy: policy.value }) }), data => { Object.assign(group, data); openPolicySheet(group); });
    }
  });

  document.addEventListener('submit', event => {
    const aiForm = event.target.closest('[data-ai-form]');
    if (aiForm) {
      event.preventDefault();
      const input = aiForm.querySelector('input[name="question"]');
      const question = input.value.trim();
      if (!question) return;
      appendAIQuestion(question);
      input.value = '';
      return;
    }

    const quickAdd = event.target.closest('#quick-add-form');
    if (quickAdd) {
      event.preventDefault();
      const input = quickAdd.querySelector('input[name="title"]');
      const title = input.value.trim();
      if (!title) return showToast('先写一句任务标题', true);
      const due = dateToDue(quickAdd.querySelector('input[name="dueDate"]').value);
      const submit = quickAdd.querySelector('button');
      return write(submit, () => request('/api/tasks', { method: 'POST', body: JSON.stringify({ title, ...due }) }), data => { state.tasks.unshift(data); });
    }
    const settingsForm = event.target.closest('#settings-form');
    if (settingsForm) {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(settingsForm).entries());
      data.retryCount = Number(data.retryCount || 0);
      settingsDraftDirty = true;
      const saveButton = $('[data-save-settings]');
      if (saveButton) saveButton.click();
      return;
    }
  });

  window.addEventListener('popstate', () => { currentPath = window.location.pathname; render(); });
  window.addEventListener('keydown', event => { if (event.key === 'Escape') $('#sheet-root').innerHTML = ''; });
  window.addEventListener('online', () => showToast('网络已恢复'));
  window.addEventListener('offline', () => showToast('当前离线，写操作不会假装成功', true));
  let pullStartY = 0;
  window.addEventListener('touchstart', event => { if (window.scrollY === 0) pullStartY = event.touches[0].clientY; }, { passive: true });
  window.addEventListener('touchend', async event => {
    if (!pullStartY || event.changedTouches[0].clientY - pullStartY < 70) return;
    pullStartY = 0;
    try {
      const fresh = await request('/api/bootstrap');
      Object.assign(state, fresh);
      render();
      showToast('已刷新');
    } catch (error) { showToast('没刷新，重试', true); }
  }, { passive: true });

  render();
  if (window.location.hash === '#ai') openAIPanel();
})();
