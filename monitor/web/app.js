import {capture,dates,persist} from "/evidence.js";
const $ = id=>document.getElementById(id);
const node=(tag,text)=>Object.assign(document.createElement(tag),{textContent:text});
const groups = {activity:"Actividad y throughput",latency:"Latencia firmada",lag:"Kafka",resources:"Recursos EC2",containers:"Contenedores Docker",errors:"Errores"};
const bogota=new Intl.DateTimeFormat("es-CO",{timeZone:"America/Bogota",dateStyle:"short",timeStyle:"medium"});
let record, paused=false,busy=false;
function render(data) {
  record=data.record;
  const panel=$("panel");
  panel.replaceChildren(node("h2",record?.stack || "Esperando métricas"),node("p","Histórico NDJSON · "+data.session+"\\metrics.ndjson"));
  if(data.error!=null) panel.append(node("p","ERROR · El recolector terminó con código "+data.error));
  $("save").disabled=!record;
  if(!record){panel.append(node("p","NO DATA"));return;}
  const elapsed=Math.max(0,(Date.now()-Date.parse(record.time_utc))/1000);
  panel.append(node("p","Última observación · "+bogota.format(new Date(record.time_utc))+" (UTC-05:00) · "+elapsed.toFixed(1)+" s"));
  for(const [key,title] of Object.entries(groups)){
    const section=node("section","");
    panel.append(section);
    section.append(node("h2",title));
    const rows=record[key]||[];
    if(!rows.length){section.append(node("p","NO DATA"));continue;}
    if(key==="errors"){rows.forEach(e=>section.append(node("p","ERROR · "+e)));continue;}
    const keys=Object.keys(rows[0]);
    const chunks=key==="activity"?[keys.slice(0,9),[keys[0],...keys.slice(9,16)],[keys[0],...keys.slice(16)]]:[keys];
    for(const fields of chunks){
      const table=node("table",""), tr=table.insertRow();
      fields.forEach(k=>tr.append(node("th",k)));
      for(const row of rows){
        const line=table.insertRow();
        const age=row.Age_s==null?null:Number(row.Age_s)+elapsed;
        for(const k of fields){
          let val=row[k];
          if(k==="Age_s" && age!=null) val=age.toFixed(1);
          if(k==="Status" && ["ACTIVE","INACTIVE"].includes(val) && age>({activity:15,latency:30,lag:60,resources:120}[key])) val="STALE";
          line.insertCell().textContent=val??"—";
        }
      }
      section.append(table);
    }
  }
}
async function update(){
  if(busy)return;
  busy=true;
  try{
    const r=await fetch("/local/metrics",{cache:"no-store"});
    if(!r.ok)throw Error("HTTP "+r.status);
    render(await r.json());
  }catch(e){$("message").textContent="ERROR · "+e.message;}
  finally{busy=false;}
}
$("refresh").onclick=update;
$("pause").onclick=()=>{paused=!paused;$("pause").textContent=paused?"Reanudar":"Pausar";if(!paused)update();};
$("save").onclick=async()=>{
  try{
    const panel=$("panel"),meta={...dates(),record,panel_text:panel.innerText};
    const png=capture(panel,["Monitor de infraestructura · "+meta.export_colombia]);
    $("message").textContent=await persist(meta,{"01_Monitor.png":png},true);
  }catch(e){$("message").textContent="ERROR · "+e.message;}
};
setInterval(()=>{if(!paused)update();},3000);
update();

