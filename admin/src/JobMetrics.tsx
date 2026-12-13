import { num } from './ui'
import './job-metrics.css'

const phases: Record<string, string> = {
  fetching_bundle:'获取提交包', fetching_cache:'获取缓存', compiling_deps:'编译依赖',
  compiling:'编译', replaying:'回放', checking_statement:'检查命题',
}
const measured = (v:unknown) => typeof v==='number' && Number.isFinite(v) && v>=0 ? v : null
const count = (v:unknown) => Number.isSafeInteger(v) ? measured(v) : null
const text = (v:unknown, limit:number) => typeof v==='string' && v.length<=limit ? v.trim() : ''

function percent(ratio:number) {
  if (ratio>0 && ratio<0.001) return '<0.1%'
  if (ratio<1 && ratio>0.999) return '>99.9%'
  return num(Math.round(ratio*1000)/10)+'%'
}

function phase(m:Record<string,unknown>, key:'compile'|'replay', label:string) {
  const read = (field:string) => count(m[key+'_'+field])
  const done = read('modules_done'), total = read('modules_total')
  const bytes = read('bytes_done'), size = read('bytes_total')
  const steps = read('backoff_steps'), profile = text(m[key+'_final_profile'],16)
  // Only CI knows the effective completion ratio, including partial replay telemetry.
  const reported = measured(m[key+'_completion_ratio'])
  const ratio = reported!=null && reported<=1 ? reported : null
  if (!profile && [done,total,bytes,size,steps,ratio].every(v=>v==null)) return null
  return <div className="ci-phase">
    <div className="ci-progress">
      <strong>{label}</strong>
      {ratio==null ? <span className="ci-missing" title="未上报 · Not reported"/> :
        <progress aria-label={label} max={1} value={ratio} title="模块与字节进度的较小值 · Minimum of module and byte progress"/>}
      <b>{ratio==null ? '—' : percent(ratio)}</b>
    </div>
    <div className="ci-counts">
      {(done!=null || total!=null) && <span title="Modules completed / total">模块 {numOrDash(done)} / {numOrDash(total)}</span>}
      {(bytes!=null || size!=null) && <span title="Bytes completed / total">字节 {numOrDash(bytes)} / {numOrDash(size)}</span>}
      {steps!=null && <span title="OOM backoff steps">降档 {num(steps)} 次</span>}
      {profile && <span title="Final concurrency profile">最终档位 <code>{profile}</code></span>}
    </div>
  </div>
}

const numOrDash = (v:number|null) => v==null ? '—' : num(v)
const mb = (v:number|null) => v==null ? '—' : (v>0 && v<0.001 ? '<0.001' : num(v))+' MB'

export function JobMetrics({value,batch}:{value:unknown;batch:boolean}) {
  if (!value || typeof value!=='object' || Array.isArray(value)) return null
  const m = value as Record<string, unknown>
  const failed = text(m.failure_phase,32)
  const compile = phase(m,'compile','编译 Compile')
  const replay = phase(m,'replay','回放 Replay')
  const peak = measured(m.peak_mem_mb), ram = measured(m.peak_ram_mb), swap = measured(m.peak_swap_mb)
  const cpu = count(m.observed_sandbox_cpu_usec)
  const resources = [peak,ram,swap,cpu].some(v=>v!=null)
  if (!failed && !compile && !replay && !resources) return null
  return <section className="ci-metrics" aria-label="CI 作业指标">
    <div className="ci-heading">
      <h3>执行指标 <span className="muted">CI v4</span></h3>
      {failed && <strong title="Failure phase">失败阶段 · {Object.hasOwn(phases,failed) && phases[failed]} <code>{failed}</code></strong>}
    </div>
    {batch && <p title="These metrics cover only the statement that ended the job.">批量检查仅显示触发作业结束的子项指标。</p>}
    {compile}
    {replay}
    {resources && <dl>
      {peak!=null && <div><dt title="Peak memory">内存峰值</dt><dd>{mb(peak)}</dd></div>}
      {(ram!=null || swap!=null) && <>
        <div><dt title="Peak RAM">RAM 峰值</dt><dd>{mb(ram)}</dd></div>
        <div><dt title="Peak ZRAM">ZRAM 峰值</dt><dd>{mb(swap)}</dd></div>
      </>}
      {cpu!=null && <div><dt title="沙箱 CPU 时间下界 · Sampled lower bound on sandbox CPU time">CPU 采样下界</dt><dd>{num(cpu/1000)} ms</dd></div>}
    </dl>}
  </section>
}
