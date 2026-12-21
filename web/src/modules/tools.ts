/**
 * 工具层：把 Basalt 的 tool_calls 变成"能真干活"的闭环。
 *
 * 为什么放在前端而不是 Python：
 *   · 干活的手（read_file / run_python / 截图 …）本来就都在 Python 侧的 pywebview api 里，
 *     前端一行 invoke 就能用，不需要再开一层 RPC；
 *   · 轨迹要画在聊天流里，循环放在前端就不用跨进程回传中间态；
 *   · 哪一步失败了，前端能立刻停止并把错误挂在对应的工具卡片上，不影响整轮对话。
 *
 * 三条硬约束：
 *   1. 任何工具抛错都不许冒到外面 —— 一律转成 tool 消息回填给模型，让它自己决定下一步。
 *   2. 结果必须截断（默认 4000 字），否则一次 list_dir 就能把上下文撑爆。
 *   3. 写/执行类工具默认要问人；没人应答（60s）按拒绝处理，绝不擅自执行。
 */

import { invoke } from '../bridge/api';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Any = any;

export interface ToolCall {
  id?: string;
  function?: { name?: string; arguments?: Any };
}

export type ToolMsg = {
  role: 'tool';
  tool_name: string;
  tool_call_id?: string;
  content: string;
  ts: number;
  state?: 'run' | 'ok' | 'deny' | 'err';
  preview?: string;
};

type Level = 'read' | 'exec' | 'write';

interface ToolDef {
  name: string;
  label: string;
  desc: string;
  params: Record<string, Any>;
  level: Level;
  timeout: number;
  run: (a: Any) => Promise<Any>;
  /** 一句话概括这次调用干了什么，给轨迹卡片用 */
  brief: (a: Any) => string;
}

const MAX_RESULT = 4000;

/** 后端 api 句柄；pywebview 还没就绪时返回 undefined，调用方一律可选链 */
function api(): Any | undefined {
  return (window as Any).pywebview?.api;
}

function clip(s: string, n = MAX_RESULT): string {
  const t = String(s ?? '');
  return t.length > n ? t.slice(0, n) + `\n…（已截断，原长 ${t.length} 字）` : t;
}

function asText(r: Any): string {
  if (r == null) return '';
  if (typeof r === 'string') return r;
  if (typeof r === 'object') {
    // read_file 返回 {name, text}，直接给模型看正文更省事
    if (typeof r.text === 'string') return r.text;
    try {
      return JSON.stringify(r, null, 2);
    } catch {
      return String(r);
    }
  }
  return String(r);
}

// ---------------------------------------------------------------- 工具表
// 只放"这台机器上真能用"的：每一个都对应大肥鱼AI.py 里已经 expose 的函数。
// 能力再大但接不上的一律不放，免得模型调了发现是空的。
const TOOLS: ToolDef[] = [
  {
    name: 'read_file',
    label: '读文件',
    desc: '读取这台电脑上的文本文件（txt/md/py/json/csv/代码等，也支持 PDF 前 20 页）。用户提到具体文件时用它。',
    params: {
      type: 'object',
      properties: { path: { type: 'string', description: '文件的绝对路径，例如 C:\\Users\\me\\Desktop\\笔记.txt' } },
      required: ['path']
    },
    level: 'read',
    timeout: 25_000,
    run: (a) => invoke('read_file', [String(a.path || '')], { timeout: 25_000 }),
    brief: (a) => String(a.path || '')
  },
  {
    name: 'list_dir',
    label: '列目录',
    desc: '列出某个目录下的文件和文件夹。不传路径就列桌面。用户问"我桌面有什么""这个文件夹里都有啥"时用它。',
    params: {
      type: 'object',
      properties: { path: { type: 'string', description: '目录绝对路径，可省略（默认桌面）' } }
    },
    level: 'read',
    timeout: 20_000,
    run: (a) => invoke('list_dir', [a.path ? String(a.path) : null], { timeout: 20_000 }),
    brief: (a) => String(a.path || '桌面')
  },
  {
    name: 'web_search',
    label: '联网搜索',
    desc: '联网搜索最新的网页信息。需要时效性内容（新闻、价格、今天的事）时用它，不要靠记忆编。',
    params: {
      type: 'object',
      properties: { query: { type: 'string', description: '搜索关键词' } },
      required: ['query']
    },
    level: 'read',
    timeout: 40_000,
    run: (a) => invoke('web_search', [String(a.query || '')], { timeout: 40_000 }),
    brief: (a) => String(a.query || '')
  },
  {
    name: 'run_python',
    label: '跑代码',
    desc: '在这台电脑上执行一小段 Python，用来自动化处理文件、算数、批量改名这类活。用户明确要"帮我跑一下"再用。',
    params: {
      type: 'object',
      properties: { code: { type: 'string', description: '要执行的 Python 代码' } },
      required: ['code']
    },
    level: 'exec',
    timeout: 120_000,
    run: (a) => invoke('run_python', [String(a.code || '')], { timeout: 120_000 }),
    brief: (a) => String(a.code || '').split('\n')[0].slice(0, 60)
  },
  {
    name: 'take_screenshot',
    label: '截屏',
    desc: '截取当前屏幕，用户问"我屏幕上这是什么"或需要看界面状态时用。',
    params: { type: 'object', properties: {} },
    level: 'read',
    timeout: 25_000,
    run: () => invoke('take_screenshot', [], { timeout: 25_000 }),
    brief: () => '当前屏幕'
  },
  {
    name: 'open_path',
    label: '打开',
    desc: '用系统默认程序打开一个文件或文件夹。用户说"帮我打开这个"时用。',
    params: {
      type: 'object',
      properties: { path: { type: 'string', description: '文件或文件夹绝对路径' } },
      required: ['path']
    },
    level: 'write',
    timeout: 15_000,
    run: (a) => invoke('open_folder', [String(a.path || '')], { timeout: 15_000 }),
    brief: (a) => String(a.path || '')
  },
  {
    name: 'dsh_task',
    label: '派给工作区',
    desc:
      '把一件多步骤的活派给本机的 DSH 工作区内核：它在独立进程里跑，能读文件、跑命令、' +
      '用装好的市场插件（读图、生成图、画架构图等）。适合“整理这个文件夹”“看这几张图说结论”' +
      '“跑个多步任务”；一句话就能答的简单问题不要派。',
    params: {
      type: 'object',
      properties: {
        task: {
          type: 'string',
          description: '交给工作区的完整任务描述：目标、涉及的文件或目录路径、期望产出，一次说清楚'
        },
        images: {
          type: 'array',
          items: { type: 'string' },
          description: '要一起看的本地图片绝对路径（可选，最多 6 张）'
        }
      },
      required: ['task']
    },
    level: 'exec',
    timeout: 140_000,
    run: async (a) => {
      const imgs = Array.isArray(a.images) ? a.images.map((x: Any) => String(x)) : [];
      // 带上主界面当前模型，让工作区跟主对话用同一个（用户在顶上手动切）
      let m = '';
      try {
        const fn = (window as Any).__dfyCurrentModel;
        if (typeof fn === 'function') m = String(fn() || '');
      } catch (e) { m = ''; }
      const r: Any = await invoke('dshwork_task', [String(a.task || ''), imgs, m], { timeout: 140_000 });
      if (!r) return '工作区没有返回（可能被中断）';
      if (r.ok === false) return '工作区失败：' + (r.error || '未知原因');
      const used = Array.isArray(r.tools) && r.tools.length ? '，用了 ' + r.tools.join('、') : '';
      return (
        String(r.answer || '（工作区没给答案）') +
        '\n\n—— 来自 DSH 工作区：' + (r.steps || 0) + ' 步' + used + '，' +
        Math.round((r.ms || 0) / 100) / 10 + ' 秒'
      );
    },
    brief: (a) => String(a.task || '').slice(0, 60)
  },
  {
    name: 'memory_search',
    label: '查记忆',
    desc: '翻自己的长期记忆。用户问「我之前跟你说过什么」「工作任务里定过什么」时用它，不要凭印象答。',
    params: {
      type: 'object',
      properties: {
        query: { type: 'string', description: '要找的内容关键词，比如「液冷机房」「Revit 课程」' },
        scope: {
          type: 'string',
          description: 'all / dsh / global / proj:<id>，默认 all'
        }
      },
      required: ['query']
    },
    level: 'read',
    timeout: 10_000,
    run: async (a) => {
      const r: Any = await invoke('memory_search', [String(a.query || ''), String(a.scope || 'all')], {
        timeout: 10_000
      });
      return asText(r);
    },
    brief: (a) => '查记忆：' + String(a.query || '').slice(0, 40)
  },
  {
    name: 'library_search',
    label: '查资料库',
    desc: '检索用户放进「资料库」的文档（pdf/word/excel/ppt/文本，按内容片段+文件名+语义混合召回）。用户问“资料库里有没有…”“我之前放进去的那份文档怎么说的”时用它；返回片段和 rel，要读更多用 library_read。',
    params: {
      type: 'object',
      properties: {
        query: { type: 'string', description: '要找的内容，自然语言或关键词都行' },
        top: { type: 'integer', description: '返回几条片段，默认 6，最多 12' }
      },
      required: ['query']
    },
    level: 'read',
    timeout: 15_000,
    run: async (a) => {
      const r: Any = await invoke(
        'lib_search_text',
        [String(a.query || ''), Number(a.top || 6)],
        { timeout: 15_000 }
      );
      return asText(r);
    },
    brief: (a) => '查资料库：' + String(a.query || '').slice(0, 40)
  },
  {
    name: 'library_read',
    label: '读资料库',
    desc: '按 library_search 返回的 rel 读资料库文档正文（支持 txt/md/代码/pdf/docx/xlsx/pptx 抽取正文）。长文档分段读，用 offset 续读。',
    params: {
      type: 'object',
      properties: {
        rel: { type: 'string', description: '资料库内相对路径（library_search 结果里的 rel）' },
        offset: { type: 'integer', description: '从第几个字符开始读，默认 0' },
        chars: { type: 'integer', description: '读多少字，默认 4000，范围 200–8000' }
      },
      required: ['rel']
    },
    level: 'read',
    timeout: 15_000,
    run: async (a) => {
      const r: Any = await invoke(
        'lib_read_text',
        [String(a.rel || ''), Number(a.offset || 0), Number(a.chars || 4000)],
        { timeout: 15_000 }
      );
      return asText(r);
    },
    brief: (a) => '读资料库：' + String(a.rel || '').slice(0, 40)
  },
  {
    name: 'skill',
    label: '技能目录',
    desc: '列出可用技能，或读取某个技能的说明书开头。要按某项技能的固定流程干活时先用它取说明书。',
    params: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['list', 'open'],
          description: 'list 列目录；open 取某个技能的说明书开头'
        },
        id: { type: 'string', description: 'open 时必填，技能 id（从 list 拿）' }
      },
      required: ['action']
    },
    level: 'read',
    timeout: 15_000,
    run: async (a) => {
      const act = String(a.action || 'list');
      if (act === 'open') {
        const r: Any = await invoke('skill_open', [String(a.id || '')], { timeout: 15_000 });
        if (r && r.ok === false) return '取说明书失败：' + (r.error || '未知原因');
        return asText(r);
      }
      const r: Any = await invoke('skill_list', [], { timeout: 15_000 });
      if (r && r.ok === false) return '列技能失败：' + (r.error || '未知原因');
      return asText(r);
    },
    brief: (a) => (String(a.action || 'list') === 'open' ? '取说明书：' + String(a.id || '') : '列出技能')
  },
  {
    name: 'skill_run',
    label: '执行技能',
    desc: '在隔离子代理里按某个技能的流程完成具体任务，只回结论和产物路径，不把中间步骤带回来。',
    params: {
      type: 'object',
      properties: {
        id: { type: 'string', description: '技能 id' },
        task: {
          type: 'string',
          description: '交给该技能的任务：目标、输入文件在哪、产物写到哪，一次说清楚'
        }
      },
      required: ['id', 'task']
    },
    level: 'exec',
    timeout: 600_000,
    run: async (a) => {
      const r: Any = await invoke('skill_run', [String(a.id || ''), String(a.task || '')], {
        timeout: 600_000
      });
      if (!r) return '技能没有返回（可能被打断）';
      if (r.ok === false) return '技能执行失败：' + (r.error || '未知原因');
      return String(r.summary || '') + (r.truncated ? '\n（结果较长，已截断）' : '');
    },
    brief: (a) => String(a.id || '') + '：' + String(a.task || '').slice(0, 50)
  }
];

const byName = new Map(TOOLS.map((t) => [t.name, t]));

/** 给模型看的 tools 定义（Ollama / OpenAI 同一套 schema） */
export function toolSchemas(): Any[] {
  return TOOLS.map((t) => ({
    type: 'function',
    function: { name: t.name, description: t.desc, parameters: t.params }
  }));
}

// ---------------------------------------------------------------- 元数据对齐
// 工具的「名字 / 说明 / 参数 / 等级」后端正本是 dfy_tools.TOOLS（dfy_tools.schemas()）。
// 前端只保留真正属于前端的东西：执行器 run() 和一句话摘要 brief()。
// 启动时从后端拉一次，以它为准覆盖本地副本；后端不可用时安静退回本地副本。
interface RemoteMeta { label?: string; desc?: string; params?: Any; level?: Level }
let remoteMeta: Map<string, RemoteMeta> | null = null;

export async function syncTools(api?: Any): Promise<{
  ok: boolean; total?: number; patched?: number;
  missingLocal?: string[]; missingRemote?: string[]; error?: string;
}> {
  stats.toolSyncs++;
  try {
    const a = api || (window as Any).pywebview?.api || null;
    if (!a || typeof a.tool_list !== 'function') return { ok: false, error: '接口不可用' };
    const [lst, sch] = await Promise.all([
      Promise.resolve(a.tool_list()),
      typeof a.tool_schemas === 'function' ? Promise.resolve(a.tool_schemas()) : Promise.resolve([])
    ]);
    const listArr: Any[] = Array.isArray(lst) ? lst : [];
    const schArr: Any[] = Array.isArray(sch) ? sch : [];
    const byFn = new Map<string, Any>();
    for (const s of schArr) {
      const fn = s && s.function;
      if (fn && fn.name) byFn.set(String(fn.name), fn);
    }
    const meta = new Map<string, RemoteMeta>();
    for (const t of listArr) {
      if (!t || !t.name) continue;
      const fn = byFn.get(String(t.name)) || {};
      meta.set(String(t.name), {
        label: t.label,
        level: t.level,
        desc: fn.description,
        params: fn.parameters
      } as RemoteMeta);
    }
    if (!meta.size) return { ok: false, error: '后端工具清单为空' };
    remoteMeta = meta;

    // 只覆盖后端确实给了的字段，本地执行器 run/brief/timeout 永远保留
    let patched = 0;
    for (const def of TOOLS) {
      const m = meta.get(def.name);
      if (!m) continue;
      let touched = false;
      if (m.label != null) { def.label = String(m.label); touched = true; }
      if (m.desc != null) { def.desc = String(m.desc); touched = true; }
      if (m.params != null) { def.params = m.params; touched = true; }
      if (m.level != null) { def.level = m.level as Level; touched = true; }
      if (touched) patched++;
    }

    const localNames = TOOLS.map((t) => t.name);
    // 后端独有工具：由主程序直接实现（不经前端 run()），本来就不在前端 TOOLS 里，不算错位、不刷 ui-error 日志。
    //   pet_character / pet_speak → 主程序 _petdd_api（《桌面日常》桌宠 MCP 桥，见 dfy_petdd.py）
    //   swarm_task / swarm_ctl → 主程序 _swarm_tool_task / _swarm_tool_ctl（蜂群编排，见 dfy_swarm.py；
    //     主对话 agent_send 走 Python 侧 _agent_impls 执行，前端只有「🐝 蜂群监工」面板 swarm.ts）
    //   worktree_util / apply_patch → 阶段 4 可选工具，仅 DFY_WORK_MODE=1（或 DFY_DSH_WORK_MODE=1）时由
    //     主程序 _agent_impls 注入执行（见 dfy_worktree.py），默认关闭，前端不注册执行器
    const BACKEND_ONLY = new Set([
      'pet_character', 'pet_speak', 'swarm_task', 'swarm_ctl', 'worktree_util', 'apply_patch'
    ]);
    // 后端有、前端没有执行器 → 不能塞进 schemas（模型调了会空转），只报出来
    const missingLocal = [...meta.keys()].filter((n) => !localNames.includes(n) && !BACKEND_ONLY.has(n));
    // 前端有、后端没有 → 多半是两边改名了，这才是真正要防的错位
    const missingRemote = localNames.filter((n) => !meta.has(n));
    stats.lastToolSync = { total: meta.size, patched, missingLocal, missingRemote };
    if (missingRemote.length || missingLocal.length) {
      try {
        (window as Any).pywebview?.api?.log_ui_error?.(
          'toolsync',
          'name mismatch',
          JSON.stringify({ missingLocal, missingRemote })
        );
      } catch { /* 日志是旁路 */ }
    }
    return { ok: true, total: meta.size, patched, missingLocal, missingRemote };
  } catch (e: Any) {
    return { ok: false, error: (e && e.message) || String(e) };
  }
}

// ---------------------------------------------------------------- 策略 / 审批
export type Policy = 'ask' | 'auto' | 'deny';

let policy: Policy = 'ask';
let dangerAlways = true;
const trusted = new Set<string>();

const DANGER_RE = /(remove-item|remove-itemproperty|shutil\.rmtree|os\.(remove|unlink|rmdir)|fs\.(rmSync|unlinkSync|rmdirSync)|\b(rm|rmdir|del|erase)\s+|format-volume|diskpart|clear-disk|shutdown|restart-computer|stop-computer|reboot|poweroff|reg\s+(add|delete|import)|regedit|set-itemproperty|set-executionpolicy|takeown|icacls|schtasks|sc\s+(delete|create|stop)|pip\s+uninstall|winget\s+uninstall|msiexec\s+\/x|uninstall-package|remove-appxpackage|stop-process|taskkill|invoke-expression|\|\s*iex\b|支付|付款|转账|下单|购买|net\s+user)/i;

function looksDangerous(args: Any): boolean {
  try {
    return DANGER_RE.test(JSON.stringify(args || {}));
  } catch {
    return false;
  }
}

export function setPolicy(p: Policy): void {
  policy = p;
}
export function getPolicy(): { policy: Policy; trusted: string[] } {
  return { policy, trusted: [...trusted] };
}
export function trustTool(name: string): void {
  trusted.add(name);
}

/**
 * 从后端把 tools_policy.json 读进来（后端 tool_policy_get 已暴露）。
 * 以前模块里的默认值是 'ask'，而后端实际是 'auto'，两条路径的审批行为不一致：
 * agent 路径（Python 侧）按文件走，前端 pump 回退路径按模块走 —— 同一个策略两个答案。
 */
export async function syncPolicy(api?: Any): Promise<{ ok: boolean; policy?: string; trusted?: string[]; error?: string }> {
  stats.syncs++;
  try {
    const a = api || (window as Any).pywebview?.api || null;
    if (!a || typeof a.tool_policy_get !== 'function') return { ok: false, error: '接口不可用' };
    const r = await a.tool_policy_get();
    if (!r || !r.policy) return { ok: false, error: '后端没返回策略' };
    setPolicy(r.policy as Policy);
    dangerAlways = r.danger_always !== false;
    trusted.clear();
    for (const t of r.trusted || []) trustTool(String(t));
    for (const t of r.session_trusted || []) trustTool(String(t));
    stats.lastSync = r.policy;
    return { ok: true, policy: r.policy, trusted: [...trusted] };
  } catch (e: Any) {
    return { ok: false, error: (e && e.message) || String(e) };
  }
}

function needsAsk(def: ToolDef, args?: Any): boolean {
  if (def.level === 'read') return false;
  const dangerous = looksDangerous(args);
  if (dangerous && dangerAlways) return true;
  if (policy === 'deny') return true;
  if (policy === 'auto') return false;
  if (trusted.has(def.name)) return false;
  return true;
}

/** 工具授权：优先走统一弹窗模块；没有模块时退回旧内联条 */
function askPermission(def: ToolDef, args: Any, preview: string): Promise<boolean> {
  const dangerous = looksDangerous(args);
  const A = (window as Any).__dfyToolApproval;
  if (A && typeof A.ask === 'function') {
    return A.ask({
      name: def.name,
      label: def.label,
      source: 'agent',
      args,
      summary: (def.brief && def.brief(args)) || '',
      risk: { dangerous, level: def.level, labels: dangerous ? ['命中高危操作规则'] : [] },
      allow_remember: !dangerous,
      timeout_sec: 90,
    }).then((d: string) => {
      if (d === 'session') trusted.add(def.name);
      return d !== 'deny';
    });
  }
  return new Promise((resolve) => {
    const box = document.getElementById('msgs');
    if (!box) return resolve(false);
    const el = document.createElement('div');
    el.className = 'tool-ask';
    el.innerHTML =
      '<div class="ta-head">🔐 要执行 <b></b>：<span class="ta-arg"></span></div>' +
      '<pre class="ta-body"></pre>' +
      '<div class="ta-btns">' +
      '<button class="ta-ok">允许一次</button>' +
      '<button class="ta-always">本会话都允许</button>' +
      '<button class="ta-no">拒绝</button>' +
      '<span class="ta-tip">60 秒不选就按拒绝处理</span>' +
      '</div>';
    (el.querySelector('.ta-head b') as HTMLElement).textContent = def.label;
    (el.querySelector('.ta-arg') as HTMLElement).textContent = def.brief({}) || '';
    const body = el.querySelector('.ta-body') as HTMLElement;
    body.textContent = preview;
    if (preview.length > 600) body.textContent = preview.slice(0, 600) + '\n…';
    box.appendChild(el);
    box.scrollTop = box.scrollHeight;

    let done = false;
    const finish = (ok: boolean, remember = false) => {
      if (done) return;
      done = true;
      window.clearTimeout(timer);
      el.remove();
      if (remember) trusted.add(def.name);
      resolve(ok);
    };
    const timer = window.setTimeout(() => finish(false), 60_000);
    (el.querySelector('.ta-ok') as HTMLElement).onclick = () => finish(true);
    (el.querySelector('.ta-always') as HTMLElement).onclick = () => finish(true, true);
    (el.querySelector('.ta-no') as HTMLElement).onclick = () => finish(false);
  });
}

// ---------------------------------------------------------------- 审计
// 后端 agent 循环自己会记账（dfy_tools.execute），前端这条路要单独报一笔，
// 否则"同一个动作走哪条路"会有两套账。只记录，不拦截，失败也不影响工具执行。
function audit(name: string, args: Any, ok: boolean, ms: number, note?: string, chars = 0): void {
  try {
    const api = (window as Any).pywebview?.api;
    if (!api?.audit_tool) return;
    const payload = note ? { ...args, _note: note } : args;
    void Promise.resolve(api.audit_tool(name, JSON.stringify(payload), ok, ms, 'legacy-pump', chars)).catch(() => undefined);
  } catch {
    /* 审计是旁路 */
  }
}

// ---------------------------------------------------------------- 单次执行
async function execOne(call: ToolCall): Promise<ToolMsg> {
  const t0 = Date.now();
  const name = String(call.function?.name || '');
  const rawArgs = call.function?.arguments;
  let args: Any = {};
  if (typeof rawArgs === 'string') {
    try {
      args = rawArgs.trim() ? JSON.parse(rawArgs) : {};
    } catch {
      args = { _raw: rawArgs };
    }
  } else if (rawArgs && typeof rawArgs === 'object') {
    args = rawArgs;
  }

  const base: ToolMsg = {
    role: 'tool',
    tool_name: name || 'unknown',
    tool_call_id: call.id,
    content: '',
    ts: Date.now(),
    state: 'run'
  };

  const def = byName.get(name);
  if (!def) {
    audit(name, args, false, 0, 'unknown-tool');
    return { ...base, state: 'err', content: `没有这个工具：${name}。可用工具：${TOOLS.map((t) => t.name).join(', ')}` };
  }

  if (needsAsk(def, args)) {
    const preview = JSON.stringify(args, null, 2);
    const ok = await askPermission(def, args, preview);
    if (!ok) {
      audit(name, args, false, Date.now() - t0, 'denied-by-user');
      return { ...base, state: 'deny', content: '用户拒绝了这次操作，没有执行。换个办法，或者先问清楚再动手。' };
    }
  }

  // 策略层：跟后端 execute() 走同一套（只补可选参数 + 加一行提示，不拦不改工具）。
  // 拿不到策略就原样跑；pre/after 都失败也不影响这次调用。
  let hints: string[] = [];
  try {
    const pre = await api()?.policy_pre?.(name, args);
    if (pre && pre.args && typeof pre.args === 'object') args = pre.args;
    if (pre && Array.isArray(pre.hints)) hints = pre.hints as string[];
  } catch {
    /* 策略是旁路 */
  }

  try {
    const r = await def.run(args);
    const text = clip(asText(r));
    void api()?.policy_after?.(name, args, true);
    audit(name, args, true, Date.now() - t0, undefined, text.length);
    const body = hints.length ? hints.join('\n') + '\n' + (text || '（工具执行完成，但没有输出）') : text || '（工具执行完成，但没有输出）';
    return { ...base, state: 'ok', content: body };
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    void api()?.policy_after?.(name, args, false);
    audit(name, args, false, Date.now() - t0, 'error: ' + msg.slice(0, 200));
    return { ...base, state: 'err', content: `工具执行失败：${msg}` };
  }
}

// ---------------------------------------------------------------- 循环
type ChatOnce = (body: Any, ai: Any) => Promise<{ tool_calls: ToolCall[]; stopped?: boolean; error?: string }>;

interface PumpOpts {
  /** 步数上限：一轮用户提问最多连着调几次工具 */
  maxSteps?: number;
  onStep?: (n: number) => void;
}

let running = false;
export function isRunning(): boolean {
  return running;
}

/**
 * 工具循环：执行 → 回填 → 再请求，直到模型不再要工具（或到步数上限）。
 * 返回最终那条 assistant 消息，调用方据此收尾（存库、渲染、插件后处理）。
 */
export async function pump(
  baseBody: Any,
  ai: Any,
  calls: ToolCall[],
  chatOnce: ChatOnce,
  opts: PumpOpts = {}
): Promise<void> {
  const maxSteps = Math.max(1, Math.min(6, opts.maxSteps ?? 4));
  const dfy = (window as Any).__dfy;
  const msgs: Any[] = dfy?.msgs;
  if (!Array.isArray(msgs)) return;

  running = true;
  // 新的一轮：让策略层的「这轮读过什么」从头算，跨轮累积会误伤
  try {
    void api()?.policy_round?.();
  } catch {
    /* 旁路 */
  }
  try {
    for (let step = 1; step <= maxSteps; step++) {
      if (!calls.length) break;
      opts.onStep?.(step);

      // assistant 的工具调用也进历史：下一轮请求必须原样带上，否则模型不知道
      // 自己刚才调了什么、结果对应哪一次（OpenAI 协议要求 tool_call_id 对得上）
      msgs.push({ role: 'assistant', content: '', tool_calls: calls, ts: Date.now() });
      dfy?.render?.();

      for (const c of calls) {
        const out = await execOne(c);
        msgs.push(out);
        dfy?.render?.();
      }

      // 重建 messages：system 原样留着，历史重新生成（时间标记/去重都会重算）
      const sys = (baseBody.messages || []).find((m: Any) => m.role === 'system');
      const hist = typeof (window as Any).buildHistMsgs === 'function' ? (window as Any).buildHistMsgs() : [];
      baseBody.messages = sys ? [sys, ...hist] : hist;

      const res = await chatOnce(baseBody, ai);
      if (res.error) {
        ai.content = (ai.content || '') + `\n\n⚠️ 工具之后请求失败：${res.error}`;
        break;
      }
      calls = res.tool_calls || [];
      dfy?.saveCurrentChat?.();
      if (res.stopped) break;
    }
    if (calls.length) {
      // 到上限还有要调的工具：如实告诉用户，别装作完成了
      (ai.content ||= '');
      ai.content += `\n\n（工具调用到了 ${maxSteps} 步上限，先停在这里。要接着做就跟我说一声。）`;
    }
  } finally {
    running = false;
  }
}

// ---------------------------------------------------------------- 渲染
/** tool 消息在聊天流里的样子：一行标题 + 可展开的原始输出 */
export function toolBubble(m: Any): string {
  const st = String(m.state || 'ok');
  const ic = st === 'run' ? '⏳' : st === 'err' ? '⚠️' : st === 'deny' ? '🚫' : '🔧';
  const label = (() => {
    const def = byName.get(String(m.tool_name || ''));
    return def ? def.label : String(m.tool_name || '工具');
  })();
  const body = String(m.content || '');
  const first = body.split('\n').filter((x) => x.trim())[0] || '';
  const summary = first.length > 70 ? first.slice(0, 70) + '…' : first;
  return (
    '<div class="tool-trace" data-st="' + st + '" onclick="this.classList.toggle(\'open\')">' +
    '<div class="tt-head">' +
    '<span class="tt-ic">' + ic + '</span>' +
    '<b class="tt-name"></b>' +
    '<span class="tt-sum"></span>' +
    '<span class="tt-tag"></span>' +
    '</div>' +
    '<pre class="tt-out"></pre>' +
    '</div>'
  )
    // 文本一律走 textContent 式填充，避免工具输出里的尖括号被当成 HTML
    .replace('<b class="tt-name"></b>', '<b class="tt-name">' + escapeHtml(label) + '</b>')
    .replace('<span class="tt-sum"></span>', '<span class="tt-sum">' + escapeHtml(summary) + '</span>')
    .replace('<span class="tt-tag"></span>', '<span class="tt-tag">' + escapeHtml(tagText(st, body, String(m.rule || ''))) + '</span>')
    .replace('<pre class="tt-out"></pre>', '<pre class="tt-out">' + escapeHtml(clip(body, 2000)) + '</pre>');
}

/** 放行依据的短词：卡片上就这一两个字的宽度，说清「为什么没问我」 */
const RULE_TXT: Record<string, string> = {
  readonly: '只读',
  policy_auto: '自动',
  trusted: '信任',
  unknown: '未注册',
  auto_grant: '全权',
  allowlist: '已允许',
  granted: '已允许'
};

function tagText(st: string, body: string, rule?: string): string {
  if (st === 'run') return '执行中';
  if (st === 'err') return '失败';
  if (st === 'deny') return '已拒绝';
  const n = body.length;
  const cnt = n > 1000 ? (n / 1000).toFixed(1) + 'k 字' : n + ' 字';
  const r = rule ? RULE_TXT[rule] : '';
  return r ? r + ' · ' + cnt : cnt;
}

function escapeHtml(s: string): string {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// ---------------------------------------------------------------- 计数
export const stats = {
  syncs: 0,
  lastSync: '' as string,
  toolSyncs: 0,
  lastToolSync: null as Any,
  pumps: 0,
  asks: 0
};

// 挂到调试出口，方便在控制台里看策略、临时改放行级别
export function exposeTools(): void {
  const w = window as Any;
  w.DFY = w.DFY || {};
  w.DFY.tools = { list: TOOLS.map((t) => ({ name: t.name, label: t.label, level: t.level })), setPolicy, getPolicy, trustTool, syncPolicy, syncTools, pump, isRunning, toolSchemas, toolBubble, stats };
  // send() 里直接取这个函数名，别改名
  w.__dfyToolSchemas = toolSchemas;
  w.__dfyPump = pump;
  w.__dfyToolBubble = toolBubble;
  // 自检出口：真跑一次工具（走完整的 needsAsk → run → audit 链路），给端到端探针用
  w.__dfyToolRun = (name: string, args: Any) =>
    execOne({
      id: 'probe-' + Date.now(),
      function: { name: String(name), arguments: JSON.stringify(args || {}) }
    });
  // 启动后把后端策略 + 工具元数据各拉一次：本地副本只是兜底，真正的答案在后端。
  // pywebview 的 api 注入比脚本晚，第一次多半拿不到，所以要重试到接口就绪为止。
  const retry = (tries: number) => {
    void Promise.all([syncPolicy(), syncTools()]).then(([p, t]) => {
      const needMore = !p.ok || !t.ok;
      if (needMore && tries > 0) setTimeout(() => retry(tries - 1), 700);
    });
  };
  retry(10);
  try {
    window.addEventListener('pywebviewready', () => retry(3));
  } catch (e) {
    /* 老环境没有这个事件 */
  }
}