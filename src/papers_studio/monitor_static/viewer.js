const $ = selector => document.querySelector(selector)
const names = {
  process_logs:'过程日志', table_changes:'表变更日志', messages:'历史对话与执行轨迹',
  context_summaries:'压缩记录', digests:'每日摘要', digest_jobs:'任务状态',
  papers:'论文', legacy_parse_keys:'解析缓存键'
}
let view = '', page = 1, query = '', request = 0, raw = false, paused = false
let previous = '', loading = false
function decoded(row) {
  const result = {...row}
  for (const [key,value] of Object.entries(row)) {
    if (typeof value === 'string' && (key.endsWith('_json') || key === 'stats')) {
      try { result[key] = JSON.parse(value) } catch { /* Preserve invalid historical JSON. */ }
    }
  }
  return result
}
function node(tag, text) {
  const el = document.createElement(tag)
  el.textContent = text
  return el
}
const pre = $('pre')
function show(item, button) {
  $('#list .active')?.classList.remove('active')
  button.classList.add('active')
  $('#label').textContent = item.id ?? item.paper_id ?? item.digest_date ?? item.digest
  $('#copy').disabled = false
  $('#copy').textContent = '复制 JSON'
  const json = JSON.stringify(decoded(item), null, 2)
  const fragment = document.createDocumentFragment()
  let start = 0
  for (const match of json.matchAll(/"(?:[^"\\]|\\.)*"/g)) {
    const end = match.index + match[0].length
    const token = document.createElement('span')
    token.className = json[end] === ':' ? 'key' : 'string'
    token.textContent = match[0]
    fragment.append(json.slice(start, match.index), token)
    start = end
  }
  fragment.append(json.slice(start))
  pre.replaceChildren(fragment)
  pre.scrollTop = 0
}
function grid(data) {
  const table = $('table')
  table.replaceChildren()
  const header = table.createTHead().insertRow()
  for (const col of data.schema) {
    const th = node('th',col.name)
    th.append(node('span',[col.type, col.pk && 'PK', col.notnull && 'NOT NULL',
      col.dflt_value != null && 'DEFAULT ' + col.dflt_value].filter(Boolean).join(' ')))
    header.append(th)
  }
  const body = table.createTBody()
  for (const item of data.items) {
    const row = body.insertRow()
    for (const col of data.schema) row.insertCell().append(node('div',item[col.name] ?? 'NULL'))
  }
}
function list(items) {
  const list = $('#list')
  list.replaceChildren()
  for (const item of items) {
    const button = document.createElement('button')
    const payload = decoded(item).data_json
    const title = item.operation || payload?.kind || item.event || item.role || item.source || item.status || item.paper_id || item.id
    const preview = item.table_name ? item.table_name + ' · ' + item.record_id :
      payload?.summary || payload?.name || payload?.message || item.content || item.summary ||
      item.title || item.digest_markdown || item.data_json || item.state_json || item.cache_key
    button.append(node('time', (item.created_at || item.updated_at || item.digest_date || '').replace('T',' ').slice(0,19)),
      node('b', title), node('p', String(preview ?? '').slice(0,120)))
    button.onclick = () => show(item,button)
    list.append(button)
  }
  list.scrollTop = 0
  if (items.length) list.firstChild.click()
  else pre.textContent = query ? '没有匹配记录' : '暂无记录'
}
async function load(auto = false) {
  const current = ++request
  loading = true
  if (!auto) {
    previous = ''
    $('#count').textContent = '正在读取…'
    $('#prev').disabled = $('#next').disabled = true
  }
  try {
    const response = await fetch('/records?' + new URLSearchParams({view,page,q:query}))
    const text = await response.text()
    if (current !== request) return
    const data = JSON.parse(text)
    if (!response.ok) throw Error(data.detail)
    $('#sync').textContent = (paused ? '已暂停 · ' : '每 2 秒 · ') + new Date().toLocaleTimeString()
    if (text === previous) return
    view = data.table
    const select = $('select')
    if (select.length !== data.tables.length || data.tables.some((t,i) => select.options[i].value !== t)) {
      select.replaceChildren(...data.tables.map(t => new Option((names[t] || '数据表') + ' · ' + t, t)))
    }
    select.value = view
    const pages = Math.max(1, Math.ceil(data.total / data.size))
    if (page > pages) { page = pages; return load() }
    $('#count').textContent = '共 ' + data.total + ' 条 · 按写入顺序倒序'
    $('#page').textContent = page + ' / ' + pages
    $('#prev').disabled = page === 1
    $('#next').disabled = page === pages
    $('#copy').disabled = true
    $('#label').textContent = pre.textContent = ''
    if (raw) grid(data)
    else list(data.items)
    previous = text
  } catch (error) {
    if (current === request) {
      previous = ''
      $('#sync').textContent = '连接异常'
      $('#count').textContent = '读取失败 · ' + error.message
      $('table').replaceChildren()
      $('#list').replaceChildren()
      pre.textContent = ''
      $('#copy').disabled = true
    }
  } finally {
    if (current === request) loading = false
  }
}
$('select').onchange = event => {
  view = event.target.value
  page = 1
  query = $('input').value = ''
  load()
}
function mode(isRaw) {
  raw = isRaw
  $('main').classList.toggle('raw',raw)
  $('#raw').classList.toggle('active',raw)
  $('#json').classList.toggle('active',!raw)
  load()
}
$('#raw').onclick = () => mode(true)
$('#json').onclick = () => mode(false)
$('form').onsubmit = event => {
  event.preventDefault()
  query = $('input').value.trim()
  page = 1
  load()
}
$('#prev').onclick = () => { page--; load() }
$('#next').onclick = () => { page++; load() }
$('#refresh').onclick = () => load()
$('#pause').onclick = () => {
  paused = !paused
  $('#pause').textContent = paused ? '恢复刷新' : '暂停刷新'
  if (paused) {
    ++request
    loading = false
    $('#sync').textContent = '已暂停'
  } else load()
}
$('#copy').onclick = async () => {
  try {
    await navigator.clipboard.writeText(pre.textContent)
    $('#copy').textContent = '已复制'
  } catch { $('#copy').textContent = '复制失败' }
}
load()
setInterval(() => { if (!paused && !loading && !document.hidden) load(true) }, 2000)
