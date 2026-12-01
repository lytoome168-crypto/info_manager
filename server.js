const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = Number(process.env.PORT || 3000);
const publicDir = path.join(__dirname, 'public');
const shell = fs.readFileSync(path.join(publicDir, 'index.html'), 'utf8');

const initialState = {
  tasks: [
    { id: 'task-1', title: '确认供应商合同的截止日', due: 'today', dueLabel: '今天 18:00', status: 'in_progress', muted: false, important: true, source: '你说的' },
    { id: 'task-2', title: '整理本周名单并发给团队', due: 'today', dueLabel: '今天 20:00', status: 'todo', muted: false, important: false, source: '系统推出的' },
    { id: 'task-3', title: '跟进上海展会订单', due: 'overdue-2', dueLabel: '逾期 2 天', status: 'todo', muted: true, important: true, source: '系统推出的' },
    { id: 'task-4', title: '补齐 11 月报销票据', due: 'tomorrow', dueLabel: '明天', status: 'todo', muted: false, important: false, source: '你说的' }
  ],
  candidates: [
    { id: 'candidate-1', group: '华东供应商', time: '今天 16:42', trigger: '你的订单', quote: '“你上周订的那批套餐，下周一就要到期了。”', expired: false, important: false, unread: true },
    { id: 'candidate-2', group: '项目协作 · 周会', time: '今天 11:08', trigger: '名单公布', quote: '“名单里有你负责的 3 位客户，周五前确认。”', expired: false, important: true, unread: true },
    { id: 'candidate-3', group: '运营通知', time: '昨天 19:26', trigger: '截止', quote: '“报名截止今晚 24 点，过时不再补登记。”', expired: true, important: false, unread: false },
    { id: 'candidate-4', group: '设计评审群', time: '周一 09:18', trigger: '点名', quote: '“@你 看一下首页的第二版，下午一起过。”', expired: false, important: true, unread: false }
  ],
  groups: [
    { id: 'group-1', name: '华东供应商', hits: 8, policy: 'speak', lastHit: '今天 16:42 · 你的订单' },
    { id: 'group-2', name: '项目协作 · 周会', hits: 5, policy: 'collect', lastHit: '今天 11:08 · 名单公布' },
    { id: 'group-3', name: '设计评审群', hits: 2, policy: 'unset', lastHit: '周一 09:18 · 点名' },
    { id: 'group-4', name: '闲聊 · 咖啡', hits: 0, policy: 'unset', lastHit: '' }
  ],
  facetCounts: [
    { id: 'daily', label: '日常', count: 6, note: '生活与零碎安排' },
    { id: 'interest', label: '兴趣', count: 3, note: '阅读、活动与灵感' },
    { id: 'work', label: '工作学习', count: 11, note: '项目、名单与截止' },
    { id: 'trying', label: '尝试中', count: 2, note: '还在观察的分面' }
  ],
  summary: { weeklyCandidates: 12, importantCandidates: 3 },
  settings: {
    quietStart: '23:00', quietEnd: '08:00', retryCount: 3,
    accessHint: '本设备的 Access 会话预计还剩 6 天',
    quietGroups: ['闲聊 · 咖啡']
  }
};

let db = JSON.parse(JSON.stringify(initialState));

function json(res, status, body) {
  const payload = JSON.stringify(body);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(payload);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let data = '';
    req.on('data', chunk => { data += chunk; if (data.length > 1e6) req.destroy(); });
    req.on('end', () => { try { resolve(data ? JSON.parse(data) : {}); } catch (err) { reject(err); } });
    req.on('error', reject);
  });
}

function render() {
  return shell.replace('<!--__STATE__-->', `<script>window.__INITIAL_STATE__ = ${JSON.stringify(db)};</script>`);
}

function findTask(id) { return db.tasks.find(task => task.id === id); }
function findCandidate(id) { return db.candidates.find(candidate => candidate.id === id); }
function findGroup(id) { return db.groups.find(group => group.id === id); }

async function handleApi(req, res, pathname) {
  try {
    if (req.method === 'GET' && pathname === '/api/bootstrap') return json(res, 200, db);

    if (req.method === 'POST' && pathname === '/api/tasks') {
      const body = await readBody(req);
      const title = String(body.title || '').trim();
      if (!title) return json(res, 422, { error: '任务标题不能为空' });
      const due = String(body.due || 'today');
      if (!/^(today|tomorrow|overdue-\d+|\d{4}-\d{2}-\d{2})$/.test(due)) return json(res, 422, { error: '截止日格式不正确' });
      const task = { id: `task-${Date.now()}`, title, due, dueLabel: String(body.dueLabel || (due === 'today' ? '今天' : due)), status: 'todo', muted: false, important: false, source: '你说的' };
      db.tasks.unshift(task);
      return json(res, 201, task);
    }

    const taskMatch = pathname.match(/^\/api\/tasks\/([^/]+)\/(status|mute|important|due)$/);
    if (req.method === 'PATCH' && taskMatch) {
      const task = findTask(taskMatch[1]);
      if (!task) return json(res, 404, { error: '任务不存在' });
      const body = await readBody(req);
      const action = taskMatch[2];
      if (action === 'status' && ['todo', 'in_progress', 'done', 'closed'].includes(body.status)) task.status = body.status;
      else if (action === 'mute') task.muted = Boolean(body.muted);
      else if (action === 'important') task.important = Boolean(body.important);
      else if (action === 'due') { task.due = body.due || 'today'; task.dueLabel = body.dueLabel || '今天'; }
      else return json(res, 422, { error: '不支持的任务动作' });
      return json(res, 200, task);
    }

    const candidateMatch = pathname.match(/^\/api\/candidates\/([^/]+)\/action$/);
    if (req.method === 'POST' && candidateMatch) {
      const candidate = findCandidate(candidateMatch[1]);
      if (!candidate) return json(res, 404, { error: '候选消息不存在' });
      const body = await readBody(req);
      if (body.action === 'important') { if (!candidate.important) db.summary.importantCandidates += 1; candidate.important = true; }
      else if (body.action === 'irrelevant') { if (candidate.important) db.summary.importantCandidates = Math.max(0, db.summary.importantCandidates - 1); candidate.important = false; candidate.relevant = false; }
      else if (body.action === 'convert_task') {
        db.tasks.unshift({ id: `task-${Date.now()}`, title: candidate.quote.replace(/[“”]/g, '').slice(0, 36), due: 'today', dueLabel: '今天', status: 'todo', muted: false, important: true, source: '系统推出的' });
        candidate.converted = true;
      } else return json(res, 422, { error: '不支持的候选动作' });
      candidate.unread = false;
      return json(res, 200, candidate);
    }

    const groupMatch = pathname.match(/^\/api\/groups\/([^/]+)\/policy$/);
    if (req.method === 'PATCH' && groupMatch) {
      const group = findGroup(groupMatch[1]);
      if (!group) return json(res, 404, { error: '群不存在' });
      const body = await readBody(req);
      if (!['unset', 'collect', 'speak'].includes(body.policy)) return json(res, 422, { error: '不支持的群策略' });
      group.policy = body.policy;
      return json(res, 200, group);
    }

    if (req.method === 'PATCH' && pathname === '/api/settings') {
      const body = await readBody(req);
      if (body.quietStart !== undefined && !/^\d{2}:\d{2}$/.test(String(body.quietStart))) return json(res, 422, { error: '静默开始时间不正确' });
      if (body.quietEnd !== undefined && !/^\d{2}:\d{2}$/.test(String(body.quietEnd))) return json(res, 422, { error: '静默结束时间不正确' });
      if (body.retryCount !== undefined && (!Number.isInteger(Number(body.retryCount)) || Number(body.retryCount) < 0 || Number(body.retryCount) > 9)) return json(res, 422, { error: '重试次数需要是 0 到 9' });
      if (body.quietGroups !== undefined && (!Array.isArray(body.quietGroups) || body.quietGroups.some(group => typeof group !== 'string'))) return json(res, 422, { error: '群设置格式不正确' });
      db.settings = { ...db.settings, ...body };
      return json(res, 200, db.settings);
    }

    return json(res, 404, { error: '接口不存在' });
  } catch (error) {
    return json(res, 500, { error: '服务暂时不可用，请重试' });
  }
}

const mime = { '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml' };
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  if (url.pathname.startsWith('/api/')) return handleApi(req, res, url.pathname);
  if (req.method !== 'GET' && req.method !== 'HEAD') return json(res, 405, { error: 'Method not allowed' });
  if (url.pathname === '/manus-routes.json') {
    res.writeHead(200, { 'Content-Type': mime['.json'] });
    return res.end(fs.readFileSync(path.join(publicDir, 'manus-routes.json')));
  }
  const safePath = url.pathname === '/' ? '/index.html' : url.pathname;
  const file = path.normalize(path.join(publicDir, safePath));
  if (file.startsWith(publicDir) && fs.existsSync(file) && fs.statSync(file).isFile()) {
    if (path.basename(file) === 'index.html') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
      return res.end(render());
    }
    res.writeHead(200, { 'Content-Type': mime[path.extname(file)] || 'application/octet-stream' });
    return res.end(fs.readFileSync(file));
  }
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(render());
});

server.listen(PORT, '0.0.0.0', () => console.log(`Fortuna listening on ${PORT}`));
