import { useState, type ReactNode } from 'react'
import { ArrowUpRight, Boxes, ChevronRight, CircleCheckBig, GitBranch, Flag, Layers, Send, Timer, type LucideIcon } from 'lucide-react'
import { useConsole, useQuery } from './api'
import { Badge, num, State, time } from './ui'
import { Recent, type RecentSubmission } from './Submissions'

type Bucket = {ts:number; total:number; accepted:number}
type Desk = {slug:string; title_zh:string; title_en:string; visibility:string; total:number; open:number; ready:number; proved:number; refuted:number; closed:number}
type ProgressData = {
  tasks: Record<string,number>; desks: Desk[]; generated_at: number; pending_flags:number; pending_routes:number
}
type Dashboard = ProgressData & {
  jobs: Record<string,number>; submissions: Record<string,number>; trend: Bucket[]; recent?: RecentSubmission[]
}
const percent = (n:number, total:number) => total ? (100*n/total).toFixed(1)+'%' : '—'
const ranges = {'24h':'24 小时', '7d':'7 天', '30d':'30 天'}
type Period = keyof typeof ranges
const colors = ['#6156ed','#12b497','#ffb04b','#b4bbcd']

export function Stat({icon: Icon, label, value, foot, href, color=0}: {
  icon: LucideIcon; label: string; value: ReactNode; foot: ReactNode; href?: string; color?:number
}) {
  const content = <><div className="stat-name"><span>{label}</span><span className={'stat-icon c'+color}><Icon/></span></div>
    <div className="stat-value">{value}</div><div className="stat-foot">{foot}</div></>
  return href ? <a className="stat panel" href={'#'+href}>{content}</a> : <div className="stat panel">{content}</div>
}

function TrendChart({data, range}: {data: Bucket[]; range: Period}) {
  const [focus, setFocus] = useState<number|null>(null)
  const peak = Math.max(1, ...data.map(d=>d.total))
  const power = 0.5 * 10 ** Math.floor(Math.log10(peak/4))
  const step = Math.ceil(Math.ceil(peak/4/power)*power)
  const x = (i:number) => 600*i/(data.length-1)
  const y = (n:number) => 192 - n*48/step
  const label = (t:number) => range === '24h' ? time(t).slice(11,16) : time(t).slice(5,10)
  const index = focus == null ? null : Math.min(data.length-1, focus)
  const active = index == null ? null : data[index]
  function line(field:'total'|'accepted') {
    // Monotone horizontal tangents at sample points never overshoot counts.
    return data.map((d,i) => {
      if (i === 0) return 'M0,'+y(d[field])
      const mid = (x(i-1)+x(i))/2
      return ' C'+mid+','+y(data[i-1][field])+' '+mid+','+y(d[field])+' '+x(i)+','+y(d[field])
    }).join('')
  }
  return <div className="chart-area">
    <div className="legend"><span><i/>提交数</span><span><i/>已通过</span></div>
    <div className="plot" onPointerMove={e=>{
      const box = e.currentTarget.getBoundingClientRect()
      setFocus(Math.max(0,Math.round((e.clientX-box.left)/box.width*(data.length-1))))
    }} onPointerLeave={()=>setFocus(null)} tabIndex={0} role="group" aria-label="提交趋势，使用左右方向键查看各时段"
      onBlur={()=>setFocus(null)} onKeyDown={e=>{
        if (e.key==='ArrowRight'||e.key==='ArrowLeft') {
          e.preventDefault()
          setFocus(index===null ? 0 : Math.max(0,Math.min(data.length-1,index+(e.key==='ArrowRight'?1:-1))))
        }
      }}>
      {[0,1,2,3,4].map(n=><span key={n} className="tick" style={{bottom:n*25+'%'}}>{num(n*step)}</span>)}
      {Array.from({length: 6},(_,i)=>Math.round(i*(data.length-1)/5)).map(i=><span key={i} className="xtick" style={{left:x(i)/6+'%'}}>{label(data[i].ts)}</span>)}
      <svg viewBox="0 0 600 192" preserveAspectRatio="none" aria-hidden="true">
        <defs><linearGradient id="area" x1="0" x2="0" y1="0" y2="1"><stop stopColor="#7772ff" stopOpacity=".24"/><stop offset="1" stopColor="#7772ff" stopOpacity=".018"/></linearGradient></defs>
        <path d={line('total')+' L600 192 H0 Z'} fill="url(#area)"/>
        {(['total','accepted'] as const).map((k,i)=><path key={k} d={line(k)} stroke={colors[i]} strokeWidth="2.35" fill="none" vectorEffect="non-scaling-stroke"/>)}
      </svg>
      {active && index!==null && <div className="guide" style={{left:x(index)/6+'%'}}>
        <div role="status" className={'tooltip'+(index>data.length/2?' flip':'')}>{time(active.ts).slice(0,16)}<br/>提交 {num(active.total)}　通过 {num(active.accepted)}</div>
        {(['total','accepted'] as const).map((k,i)=><b key={k} style={{top:y(active[k])/1.92+'%',background:colors[i]}}/>)}
      </div>}
    </div>
  </div>
}

function Distribution({tasks, total}: {tasks: Record<string,number>; total: number}) {
  const entries = [['open','开放中'],['proved','已证明'],['refuted','已反驳'],['closed','已关闭']]
  let offset = 0
  return <section className="panel distribution">
    <div className="panel-head"><h2>任务分布</h2><a className="more" href="#tasks">任务管理<ChevronRight/></a></div>
    <div className="ring-wrap">
      <div className="ring">
        <svg viewBox="0 0 120 120" aria-label="各状态任务占比">
          <circle cx="60" cy="60" r="50" fill="none" stroke="#eef0f6" strokeWidth="14"/>
          {entries.map(([key,label],i)=>{
            const share = total ? tasks[key]*100/total : 0
            const start = offset
            offset+=share
            return share ? <circle key={key} cx="60" cy="60" r="50" pathLength={100} fill="none" strokeWidth="14"
              transform="rotate(-90 60 60)" stroke={colors[i]} strokeDasharray={Math.max(share*.7,share-(share===100?0:.65))+' 100'} strokeDashoffset={-start}>
              <title>{label} {percent(tasks[key],total)}</title></circle> : null
          })}
        </svg>
        <div><b>{percent((tasks.proved||0)+(tasks.refuted||0), total)}</b><small>已解决</small></div>
      </div>
      <div className="ring-labels">{entries.map(([key,label],i)=><a key={key} href={'#tasks?status='+key}>
        <i style={{background:colors[i]}}/>{label}<b>{num(tasks[key]||0)}</b></a>)}</div>
    </div>
  </section>
}

function Progress({desks}: {desks:Desk[]}) {
  const [sort, setSort] = useState('total')
  const solved = (d:Desk)=>(d.proved+d.refuted)/(d.total||1)
  const score = (d:Desk)=>sort==='ratio'?solved(d):sort==='ready'?d.ready:d.total
  return <section className="panel">
    <div className="panel-head"><h2>各桌解题进度</h2>
      <select aria-label="排序" value={sort} onChange={e=>setSort(e.target.value)}>
        <option value="total">按任务总数</option><option value="ratio">按解决率</option><option value="ready">按可认领数</option>
      </select></div>
    <div className="table-wrap"><table><thead><tr><th>研究桌</th><th>任务总数</th><th>开放</th><th>就绪</th><th>已证明</th><th>已反驳</th><th>已关闭</th><th>解决率</th><th/></tr></thead>
      <tbody>{[...desks].sort((a,b)=>score(b)-score(a)).map(d=><tr key={d.slug}>
        <td><b>{d.title_zh || d.title_en || d.slug}</b> {d.visibility!=='public'&&<Badge>预留</Badge>}<small className="subline">{d.slug}</small></td>
        <td>{num(d.total)}</td><td>{num(d.open)}</td>
        <td><a href={'#tasks?status=open&ready_only=1&desk='+encodeURIComponent(d.slug)}>{num(d.ready)}</a></td>
        <td>{num(d.proved)}</td><td>{num(d.refuted)}</td><td>{num(d.closed)}</td>
        <td><div className="actions"><progress max={1} value={solved(d)}/>{percent(d.proved+d.refuted,d.total)}</div></td>
        <td><a className="more" href={'#tasks?desk='+encodeURIComponent(d.slug)}>查看任务<ChevronRight/></a></td>
      </tr>)}</tbody></table></div>
    {!desks.length && <div className="query-state">暂无研究桌</div>}
  </section>
}

export default function Overview({progress}: {progress:boolean}) {
  const [range, setRange] = useState<Period>('24h')
  const {isAdmin} = useConsole()
  const query = useQuery<ProgressData | Dashboard>(progress
    ? '/api/v1/console/overview?view=progress'
    : '/api/v1/console/overview?view=dashboard&range='+range)
  const d = query.data
  if (!d) return <section className="panel"><State {...query} retry={query.reload}/></section>
  const dashboard = !progress && 'trend' in d ? d : null
  const total = d.desks.reduce((s,t)=>s+t.total,0)
  const ready = d.desks.reduce((s,t)=>s+t.ready,0)
  const accepted = dashboard?.trend.reduce((s,t)=>s+t.accepted,0) ?? 0
  const sent = dashboard?.trend.reduce((s,t)=>s+t.total,0) ?? 0
  const solved = d.tasks.proved+d.tasks.refuted
  const queue = (dashboard?.jobs.queued||0)+(dashboard?.jobs.running||0)
  return <div className="stack overview">
    <div className="stats">
      <Stat icon={Layers} label="研究任务" value={num(total)} foot={num(d.desks.length)+' 张研究桌 · '+num(ready)+' 项就绪'} href="tasks"/>
      {!dashboard ? <>
        <Stat icon={CircleCheckBig} label="已解决" value={num(solved)} foot={'占全部任务的 '+percent(solved,total)} color={1}/>
        <Stat icon={Boxes} label="开放中" value={num(d.tasks.open)} foot={num(d.tasks.open-ready)+' 项等待依赖'} color={2} href="tasks?status=open"/>
        <Stat icon={Flag} label="待审核难题" value={num(d.pending_flags)} foot="进入难题审核" color={3} href="flags"/>
      </> : <>
        <Stat icon={Send} label="提交总量" value={num(sent)} foot={ranges[range]+'内 · '+(isAdmin?'全部提交':'公开提交')} color={2} href="submissions"/>
        <Stat icon={CircleCheckBig} label="提交通过率" value={percent(accepted,sent)} foot={ranges[range]+'内 · '+num(accepted)+' 项已通过'} color={1} href="submissions?state=accepted"/>
        <Stat icon={Timer} label="CI 处理中" value={num(queue)} foot={num(dashboard.jobs.running||0)+' 运行中 · '+num(dashboard.jobs.queued||0)+' 排队中'} color={3} href="submissions?view=jobs&state=active"/>
      </>}
    </div>
    {!dashboard ? <Progress desks={d.desks}/> : <>
      <div className="overview-row">
        <section className="panel chart-panel">
          <div className="panel-head"><h2>提交趋势</h2>
            <div className="segmented">{(Object.keys(ranges) as Period[]).map(k=>
              <button key={k} aria-pressed={k===range} onClick={()=>setRange(k)}>{ranges[k]}</button>)}</div></div>
          <TrendChart data={dashboard.trend} range={range}/>
        </section>
        <Distribution tasks={d.tasks} total={total}/>
      </div>
      <div className="overview-row bottom-row">
        <Recent rows={dashboard.recent}/>
        <section className="panel shortcuts">
          <div className="panel-head"><h2>工作清单</h2><ArrowUpRight/></div>
          {([
            ['flags','待审核难题',d.pending_flags,Flag,3],
            ['routes?status=pending','待审批路线',d.pending_routes,GitBranch,0],
            ['tasks?status=open&ready_only=1','就绪任务',ready,Layers,2],
            ['submissions?state=running','验证中提交',dashboard.submissions.running || 0,Send,1],
          ] as const).map(([href,name,count,Icon,color])=>
            <a href={'#'+href} key={href}><span className={'stat-icon c'+color}><Icon/></span>{name}<b>{num(count)}</b><ChevronRight/></a>)}
        </section>
      </div>
    </>}
    <small className="muted">数据时间 {time(d.generated_at)} · 北京时间 · 任务含公开与预留内容{!progress && ' · 按提交创建时间分组，含当前时段'}</small>
  </div>
}
