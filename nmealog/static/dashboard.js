const byId = id => document.getElementById(id);
const panel = byId("readings");
const order = ["position","speedOverGround","courseOverGroundTrue","headingTrue","headingMagnetic","rateOfTurn","depth","wind","outside","water","gnss"];
function reading(label, value, note) {
  const box = document.createElement("div");
  const main = document.createElement("strong");
  const small = document.createElement("small");
  main.textContent = value;
  small.textContent = note;
  box.append(label, main, small);
  panel.append(box);
}
function format(key, value, unit) {
  if (key === "position") {
    const coord = (v, pos, neg) => Math.abs(v).toFixed(5)+"° "+(v < 0 ? neg : pos);
    return coord(value.latitude,"N","S")+"  "+coord(value.longitude,"E","W");
  }
  if (typeof value !== "number") return value;
  const [scale, offset, suffix, digits] = {
    rad:[180/Math.PI,0,"°",1], "rad/s":[10800/Math.PI,0,"°/min",1],
    "m/s":[3600/1852,0," kn",1], K:[1,-273.15," °C",1],
    Hz:[60,0," rpm",0], Pa:[0.01,0," hPa",1], ratio:[100,0,"%",1], m:[1,0," m",1]
  }[unit] || [1,0,unit ? " "+unit : "",null];
  return (digits === null ? value : (value*scale+offset).toFixed(digits))+suffix;
}
function list(id, items, tag) {
  byId(id).replaceChildren(...items.map(text => {
    const row = document.createElement(tag);
    row.textContent = text;
    if (tag === "p") row.className="warning";
    return row;
  }));
}
async function refresh() {
  try {
    const response = await fetch("api/dashboard",{cache:"no-store",signal:AbortSignal.timeout(6000)});
    if (!response.ok) throw Error();
    const {vessel,sources,heartbeat,backup,free,events,fallback,devices,warnings,logging,now,tz} = await response.json();
    const date = t => new Date(t*1000).toLocaleString(undefined,{timeZone:tz});
    const age = t => Math.max(0, Math.floor(now-Date.parse(t)/1000))+" s ago";
    byId("vessel").textContent=vessel.name||"Vessel";
    const online = heartbeat && now-heartbeat.ts < 60;
    byId("health").textContent = ["Collector "+(online?"online":"offline"),logging?"Logging enabled":"Logging paused",
      online? devices.filter(d=>d.state==="connected").length+" of "+devices.length+" devices connected":"Last reported readings", "Updated "+date(now)+" "+tz].join(" · ");
    const body=byId("instruments");
    const key=JSON.stringify(devices.map(d=>[d.id,d.name]));
    if (body.dataset.key!==key) {
      body.replaceChildren();
      for (const d of devices) {
        const row=body.insertRow();
        const link=document.createElement("a");
        link.href=d.url;
        link.textContent=d.name;
        row.insertCell().append(link);
        for(let i=0;i<3;i++)row.insertCell();
      }
      body.dataset.key=key;
    }
    devices.forEach((d,index)=>{
      const row=body.rows[index];
      row.cells[1].textContent=online||d.state==="disabled"?d.state:"Unknown";
      row.cells[2].textContent=d.seen?age(d.seen):"Never";
      row.cells[3].textContent=online?(d.providing.join(", ")||"—"):"—";
    });
    if (online && fallback.length) warnings.push("Backup in use for "+fallback.join(", "));
    if (devices.length && !vessel.navigation?.position) warnings.push("No fresh position fix.");
    list("warnings",warnings,"p");
    panel.replaceChildren();
    function walk(node) {
      const rank=k=>order.includes(k)?order.indexOf(k):order.length;
      for (const [k,v] of Object.entries(node||{}).sort(([a],[b])=>rank(a)-rank(b))) {
        if (!v || typeof v!=="object") continue;
        if (!v.$source) {walk(v);continue;}
        const source=sources[v.$source.split(".").at(-1)];
        reading((online?"":"Last reported · ")+v.meta.description,format(k,v.value,v.meta.units),(source?.label||v.$source)+" · "+age(v.timestamp));
      }
    }
    walk(vessel.navigation);
    walk(vessel.environment);
    walk(vessel.steering);
    walk(vessel.propulsion);
    list("recent",events.length?events.map(e=>date(e.received_at)+" · "+e.category+" · "+e.detail):["No events recorded."],"li");
    byId("storage").textContent=(free/1073741824).toFixed(2)+" GiB free · Last automatic backup "+(backup?date(backup):"none");
  } catch {
    byId("health").textContent="Live updates unavailable. Checking connection…";
    panel.replaceChildren();
    list("warnings",["Device status and events may be out of date."],"p");
  } finally {setTimeout(refresh,2000);}
}
refresh();
