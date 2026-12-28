const panel=document.querySelector("#readings");
function show(title,value,note){
  const item=document.createElement("div"),main=document.createElement("strong"),small=document.createElement("small");
  main.textContent=value;small.textContent=note;item.append(title,main,small);panel.append(item);
}
async function refresh(){
  try{
    const response=await fetch("api/dashboard",{cache:"no-store"});
    if(!response.ok)throw Error();
    const {vessel,sources,heartbeat,backup,free,events,fallback}=await response.json();
    document.querySelector("#vessel").textContent=vessel.name||"Vessel";
    panel.replaceChildren();
    const age=t=>Math.max(0,Math.floor(Date.now()/1000-t));
    function walk(node){
      for(const [key,n] of Object.entries(node)){
        if(!n||typeof n!=="object")continue;
        if(!n.$source){walk(n);continue;}
        if(!n.meta)continue;
        let v=n.value,u=n.meta.units||"";
        if(key==="position")v=v.latitude.toFixed(5)+", "+v.longitude.toFixed(5);
        if(u==="rad"){v*=180/Math.PI;u="°";}
        if(u==="m/s"){v*=3600/1852;u="kn";}
        if(u==="K"){v-=273.15;u="°C";}
        const id=n.$source.split(".").at(-1);
        show(n.meta.description,(typeof v==="number"?+v.toFixed(3):v)+" "+u,
          (sources[id]?.label||id)+" · "+age(Date.parse(n.timestamp)/1000)+" s ago"+(n.values?" · multiple sources":""));
      }
    }
    if(!vessel.navigation?.position)show("Position","No fresh fix","Check device status");
    walk(vessel);
    if(fallback.length)show("Fallback active",fallback.join(", "),"Preferred source unavailable or recovering");
    show("Collector",heartbeat&&age(heartbeat.ts)<60?"Online":"Offline",heartbeat?.storage_error||((free/1073741824).toFixed(2)+" GiB free"));
    show("Last automatic backup",backup?new Date(backup*1000).toLocaleDateString():"None",backup?new Date(backup*1000).toLocaleTimeString():"");
    const list=document.querySelector("#recent");list.replaceChildren();
    for(const e of events){const li=document.createElement("li");li.textContent=new Date(e.received_at*1000).toLocaleString()+" · "+e.category+" · "+e.detail;list.append(li);}
  }catch{panel.replaceChildren();show("Dashboard unavailable","Refresh failed","Check connection and login");}
  finally{setTimeout(refresh,2000);}
}
refresh();
