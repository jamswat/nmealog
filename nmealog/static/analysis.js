for(const canvas of document.querySelectorAll("canvas[data-series]")){
  const ctx=canvas.getContext("2d"), points=JSON.parse(canvas.dataset.series);
  const values=points.filter(Boolean).map(p=>p[1]), lo=Math.min(...values), hi=Math.max(...values);
  const first=points[0][0],last=points.at(-1)[0];
  ctx.font="16px system-ui"; ctx.fillStyle="#345568";
  ctx.fillText(+hi.toFixed(3),0,20);
  if(lo!==hi)ctx.fillText(+lo.toFixed(3),0,137);
  const label=t=>new Date(t*1000).toISOString().slice(0,16).replace("T"," ")+" UTC";
  ctx.fillText(label(first),0,174);ctx.fillText(label(last),430,174);
  ctx.strokeStyle="#087e83";ctx.lineWidth=2;
  let gap=true;
  for(const p of points){
    if(!p){gap=true;continue;}
    const x=75+560*(p[0]-first)/(last-first||1), y=lo===hi?20:136-120*(p[1]-lo)/(hi-lo);
    if(gap)ctx.moveTo(x,y);else ctx.lineTo(x,y);
    ctx.fillRect(x-1,y-1,3,3);gap=false;
  }
  ctx.stroke();
}
