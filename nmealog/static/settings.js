// The original input remains usable when JavaScript is unavailable.
for (const input of document.querySelectorAll('input[name^="priority_"]')) {
  const options = document.getElementById("sources").content;
  const mode = document.createElement("select");
  mode.append(new Option("Automatic","auto"),new Option("Prefer in order","prefer"),new Option("Fixed device","fixed"));
  const ids = input.value.replace(/^!/,"").split(",").map(x=>x.trim()).filter(Boolean);
  mode.value = input.value.startsWith("!")?"fixed":ids.length?"prefer":"auto";
  const list = document.createElement("div");
  list.className="choices";
  const label = input.labels[0];
  const title = label.textContent;
  input.type="hidden";
  mode.id=input.id+"-mode";
  label.htmlFor=mode.id;
  input.after(mode,list);
  input.closest(".row").nextElementSibling.hidden=true;
  function render() {
    list.replaceChildren();
    const fixed=mode.value==="fixed";
    if (mode.value==="auto") {input.value="";return;}
    const used=fixed?ids.slice(0,1):ids;
    input.value=(fixed?"!":"")+used.join(",");
    const entries=fixed?[ids[0]]:[...ids,undefined];
    entries.forEach((value,i)=>{
      const select=document.createElement("select");
      select.setAttribute("aria-label",title+" "+(i+1));
      select.add(new Option(i?"Add backup…":"Choose device…",""));
      select.required=!i;
      select.append(options.cloneNode(true));
      for (const option of select.options) {
        option.disabled=option.value!==value && used.includes(option.value);
        if (option.dataset.groups?.split(" ").includes(input.name.slice(9))) option.textContent+=" · Live";
      }
      if (value && !Array.from(select.options).some(o=>o.value===value)) select.add(new Option("Missing device #"+value,value));
      select.value=value||"";
      select.onchange=()=>{
        if (select.value) ids[i]=select.value;
        else ids.splice(i,1);
        render();
        list.querySelectorAll("select")[i]?.focus();
      };
      list.append(select);
      if (i && value) {
        const up = document.createElement("button");
        up.type="button";
        up.textContent="Move up";
        up.onclick=()=>{
          [ids[i-1],ids[i]]=[ids[i],ids[i-1]];
          render();
          list.querySelectorAll("select")[i-1].focus();
        };
        list.append(up);
      }
    });
  }
  mode.onchange=render;
  render();
}
const access=document.getElementById("access-state");
if (access) {
  function update() {
    const on=document.getElementById("api_enabled").checked;
    const global=document.getElementById("api_allowed_subnets").value.trim();
    let exposed=0;
    for (const row of document.querySelectorAll(".scroll-table tbody tr")) {
      const enabled=row.querySelector('[type=checkbox]').checked;
      const networks=row.querySelector('[type=text]');
      networks.placeholder=global||"Any network";
      networks.readOnly=!enabled || !on;
      row.classList.toggle("muted",!on||!enabled);
      if (on && enabled && !networks.value.trim() && !global) exposed++;
    }
    access.className=exposed?"warning":"";
    access.textContent=!on?"API off. All feeds are unavailable.":exposed?
      exposed+" feed(s) accessible to anyone who can reach the server. No password required.":"Only enabled feeds are available to matching networks.";
    const discovery=document.getElementById("sk_advertise");
    const available=on && document.getElementById("api_signalk_enabled").checked;
    discovery.closest(".row").classList.toggle("muted",!available);
    document.getElementById("ad-state").textContent=available?"":"Signal K discovery and streaming are inactive until both API and Signal K access are enabled.";
  }
  access.closest("form").addEventListener("input",update);
  update();
}
