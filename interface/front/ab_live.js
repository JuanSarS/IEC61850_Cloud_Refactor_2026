// IEC_AB_LIVE_20261201
const OVERLAP_US = 3_000_000;
export function durationUs(payload) {
  const m = /^-(\d+(?:\.\d+)?)(ms|s|m|h)$/.exec(payload.start);
  return m && payload.stop === "now()" ? Number(m[1]) * ({ms:1000,s:1e6,m:60e6,h:3600e6}[m[2]]) : 0;
}
const tail = (s,i) => s.epoch_sub_us_ns?.[i] ?? 0;
const key = s => s.id ?? JSON.stringify([s.field,Object.entries(s.tags || {}).sort()]);
const ns = (us,t=0) => String(BigInt(us)*1000n+BigInt(t));
const cmp = (a,i,b,j) => a.epoch_us[i]-b.epoch_us[j] || tail(a,i)-tail(b,j);
function cadence(s) {
  const counts = new Map(); let gaps=0, nonpositive=0, n=0;
  for(let i=1;i<s.epoch_us.length;i++) {
    const dt=s.epoch_us[i]-s.epoch_us[i-1];
    counts.set(dt,(counts.get(dt)||0)+1); n++;
    if(dt>312.5) gaps++; if(dt<=0) nonpositive++;
  }
  let a=null,b=null,k=0;
  for(const [dt,count] of [...counts].sort((x,y)=>x[0]-y[0])) {
    if(a===null && k+count>Math.floor((n-1)/2)) a=dt;
    if(b===null && k+count>Math.floor(n/2)) b=dt;
    k+=count;
  }
  return {median_interval_us:n?(a+b)/2:null,gaps_gt_1_5_nominal:gaps,nonpositive_intervals:nonpositive,sample_count:s.epoch_us.length};
}
export function mergeWindow(previous, delta, span, maxPoints) {
  if (!delta.aggregate?.waveform_exact || delta.aggregate?.decimated) throw Error("La respuesta incremental no es Raw exacta.");
  const end=delta.window.end_epoch_us, start=end-span;
  if(!Number.isSafeInteger(end)||!Number.isSafeInteger(start)) throw Error("Tiempo incremental invalido.");
  const old=new Map(previous.series.map(s=>[key(s),s]));
  const fresh=new Map(delta.series.map(s=>[key(s),s]));
  const empty={epoch_us:[],values:[]};
  const series=[]; let origin=null;
  for(const id of new Set([...old.keys(),...fresh.keys()])) {
    const a=old.get(id)||empty,b=fresh.get(id)||empty;
    const out={...(fresh.get(id)||old.get(id)),epoch_us:[],epoch_sub_us_ns:[],values:[],rel_us:[]};
    let i=0,j=0;
    while(i<a.epoch_us.length||j<b.epoch_us.length) {
      let source,index;
      if(i>=a.epoch_us.length) {source=b;index=j++;}
      else if(j>=b.epoch_us.length) {source=a;index=i++;}
      else {const d=cmp(a,i,b,j); if(d<0){source=a;index=i++;}else{if(d===0)i++;source=b;index=j++;}}
      const us=source.epoch_us[index], t=tail(source,index);
      if(us<start||us>=end) continue;
      const last=out.epoch_us.length-1;
      if(last>=0 && out.epoch_us[last]===us && out.epoch_sub_us_ns[last]===t) {out.values[last]=source.values[index];continue;}
      out.epoch_us.push(us);out.epoch_sub_us_ns.push(t);out.values.push(source.values[index]);
    }
    if(out.epoch_us.length>maxPoints) throw Error("Ventana Raw supera Max puntos; no se descartaron muestras.");
    if(!out.epoch_us.length)continue;
    origin=origin===null?out.epoch_us[0]:Math.min(origin,out.epoch_us[0]);
    out.cadence=cadence(out);series.push(out);
  }
  for(const s of series) s.rel_us=s.epoch_us.map(t=>t-origin);
  return {...delta,series,series_count:series.length,points:series.reduce((n,s)=>n+s.values.length,0),
    window:{...delta.window,start:ns(start),stop:ns(end),start_epoch_us:start,end_epoch_us:end,range_us:span,origin_epoch_us:origin},
    stats:{...delta.stats,incremental:true,delta_points:delta.points}};
}
export async function queryLive(api,payload,previous,automatic,lastPayload,elapsedMs) {
  const span=durationUs(payload);
  const eligible=automatic && payload.mode==="raw" && ["Measurements","ClarkeMeasurements"].includes(payload.measurement)
    && span>OVERLAP_US*2 && previous?.aggregate?.waveform_exact && previous.series?.length
    && JSON.stringify(payload)===JSON.stringify(lastPayload);
  if(!eligible) return api.querySeries(payload);
  const end=previous.window.end_epoch_us;
  if(!Number.isSafeInteger(end)||elapsedMs*1000+OVERLAP_US>=span) return api.querySeries(payload);
  const start=end-OVERLAP_US;
  const delta=await api.querySeries({...payload,start:ns(start),stop:"now()"});
  if(!Number.isSafeInteger(delta.window?.end_epoch_us)||delta.window.end_epoch_us<=end||delta.window.end_epoch_us-start>=span) return api.querySeries(payload);
  return mergeWindow(previous,delta,span,payload.max_points);
}
// All exports use half-open [A,B), exact nanosecond boundaries.
export function cropAB(result,ab) {
  const lo=BigInt(ab.start_ns),hi=BigInt(ab.end_ns);
  if(hi<=lo)throw Error("B debe ser posterior a A.");
  if(result.aggregate?.decimated || result.aggregate?.applied) throw Error("La API devolvio datos reducidos; no se exportan como Raw.");
  const series=[];let origin=null;
  const lus=Number(lo/1000n),lt=Number(lo%1000n),hus=Number(hi/1000n),ht=Number(hi%1000n);
  for(const s of result.series||[]) {
    const out={...s,epoch_us:[],epoch_sub_us_ns:[],values:[],rel_us:[]};
    for(let i=0;i<s.epoch_us.length;i++) {
      const t=s.epoch_us[i], r=tail(s,i);
      if(t<lus||(t===lus&&r<lt)||t>hus||(t===hus&&r>=ht))continue;
      out.epoch_us.push(t);out.epoch_sub_us_ns.push(r);out.values.push(s.values[i]);
    }
    if(!out.values.length)continue;
    origin=origin===null?out.epoch_us[0]:Math.min(origin,out.epoch_us[0]);
    if(result.aggregate?.waveform_exact)out.cadence=cadence(out);
    series.push(out);
  }
  for(const s of series)s.rel_us=s.epoch_us.map(t=>t-origin);
  return {...result,series,points:series.reduce((n,s)=>n+s.values.length,0),series_count:series.length,
    window:{...result.window,start:ab.start_ns,stop:ab.end_ns,start_epoch_us:lus,end_epoch_us:hus,range_us:hus-lus,origin_epoch_us:origin}};
}
export function seriesCSV(result) {
  const rows=["series_index,epoch_ns,value"];
  result.series.forEach((s,k)=>{for(let i=0;i<s.values.length;i++) rows.push(`${k},${ns(s.epoch_us[i],tail(s,i))},${s.values[i]}`);});
  return rows.join("\n")+"\n";
}
export async function storedInside(api,mp,ab) {
  // The deployed API returns the latest OVERLAPPING spectrum. Ask for an earlier
  // candidate if it crosses B. Never export an overlapping out-of-range window.
  let right=BigInt(ab.end_ns),left=BigInt(ab.start_ns);
  for(let i=0;i<8&&right>left;i++) {
    const result=await api.queryHarmonics("stored",{measure_point:mp,scope:"selection",start_ns:ab.start_ns,end_ns:String(right)});
    if(result.status!=="ok")break;
    const lo=BigInt(result.window.start_ns),hi=BigInt(result.window.end_ns);
    if(lo>=left&&hi<=BigInt(ab.end_ns)&&hi>lo)return result;
    if(lo<left||lo>=right)break;
    right=lo;
  }
  throw Error("No hay espectro almacenado completo contenido en A-B.");
}
