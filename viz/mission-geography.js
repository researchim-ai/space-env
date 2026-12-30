"use strict";
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const make = (tag, text, parent) => { const e=document.createElement(tag);e.textContent=text;if(parent)parent.append(e);return e; };
  const svg = (tag, attrs, parent) => {const e=document.createElementNS(NS,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);if(parent)parent.append(e);return e;};
  function rings(geometry) {
    if(geometry.type==="Polygon")return geometry.coordinates;
    if(geometry.type==="MultiPolygon")return geometry.coordinates.flat();
    if(geometry.type==="GeometryCollection")return geometry.geometries.flatMap(g=>["Polygon","MultiPolygon","GeometryCollection"].includes(g.type)?rings(g):[]);
    throw new Error("Unsupported map geometry");
  }
  function bounds(geometry) {
    const all=rings(geometry).flat();
    return all.reduce((b,[x,y])=>[Math.min(b[0],x),Math.min(b[1],y),Math.max(b[2],x),Math.max(b[3],y)],[Infinity,Infinity,-Infinity,-Infinity]);
  }
  function path(geometry, project) {
    return rings(geometry).map(r=>r.map((p,i)=>`${i?"L":"M"}${project(p).join(" ")}`).join(" ")+" Z").join(" ");
  }
  class MissionGeography {
    constructor() {
      this.data=null;this.zoom=1;this.pan=[0,0];this.session=null;this.selected=null;
      this.svg=document.getElementById("geo-map");this.selector=document.getElementById("map-region");
      this.selector.onchange=()=>{this.selected=this.selector.value;this.reset();};
      document.getElementById("map-reset").onclick=()=>this.reset();
      for(const id of ["map-acquired","map-delivered","map-remaining","map-usable"])document.getElementById(id).onchange=()=>this.draw();
      document.getElementById("map-zoom-in").onclick=()=>this.scale(1.5);
      document.getElementById("map-zoom-out").onclick=()=>this.scale(1/1.5);
      this.svg.onkeydown=e=>{const d={ArrowLeft:[24,0],ArrowRight:[-24,0],ArrowUp:[0,24],ArrowDown:[0,-24]}[e.key];if(d){this.pan=this.pan.map((v,i)=>v+d[i]);e.preventDefault();this.draw();}else if(["+","=","-"].includes(e.key)){e.preventDefault();this.scale(e.key==="-"?1/1.5:1.5);}};
      this.svg.onpointerdown=e=>{this.drag=[e.clientX,e.clientY,...this.pan];this.svg.setPointerCapture(e.pointerId);};
      this.svg.onpointermove=e=>{if(!this.drag)return;const matrix=this.svg.getScreenCTM().inverse(),start=new DOMPoint(this.drag[0],this.drag[1]).matrixTransform(matrix),now=new DOMPoint(e.clientX,e.clientY).matrixTransform(matrix);this.pan=[this.drag[2]+now.x-start.x,this.drag[3]+now.y-start.y];this.draw();};
      const end=()=>{this.drag=null;};this.svg.onpointerup=end;this.svg.onpointercancel=end;this.svg.onlostpointercapture=end;
      this.resizeObserver=new ResizeObserver(()=>this.draw());this.resizeObserver.observe(this.svg);
    }
    reset(){this.zoom=1;this.pan=[0,0];this.draw();}
    scale(f){this.zoom=Math.max(0.5,Math.min(32,this.zoom*f));this.draw();}
    update(data) {
      const g=data?.geography;document.getElementById("geography-panel").hidden=!g;
      if(!g){this.data=null;this.session=null;return;}
      if(this.session!==data.session_id){this.selected=null;this.zoom=1;this.pan=[0,0];}
      this.session=data.session_id;this.data=data;
      const regions=g.regions;
      this.selector.replaceChildren(...regions.map(r=>{const o=document.createElement("option");o.value=r.request_id;o.textContent=`${r.feature_id} · часть ${r.part_index+1}${r.tile_index===undefined?"":" · участок "+(r.tile_index+1)}`;return o;}));
      if(!regions.some(r=>r.request_id===this.selected))this.selected=regions[0]?.request_id;
      this.selector.value=this.selected||"";this.selector.disabled=!regions.length;
      document.getElementById("map-empty").hidden=!!regions.length;
      document.querySelector(".geo-map").hidden=!regions.length;
      const sources=document.getElementById("map-sources");sources.replaceChildren();
      for(const s of g.data_sources.sources){
        const p=make("p",s.attribution+" · "+s.license_id+" · "+s.snapshot_utc,sources);
        for(const [label,url] of [["Источник",s.source_url],["Условия",s.license_url]]) {
          try{const u=new URL(url);if(["https:","http:"].includes(u.protocol)){const a=make("a",label,p);a.href=u.href;a.target="_blank";a.rel="noopener noreferrer";}else make("span"," · "+url,p);}catch{make("span"," · "+url,p);}
        }
      }
      this.draw();
    }
    draw() {
      this.svg.replaceChildren();document.getElementById("coverage-status").textContent="";const summary=document.getElementById("map-summary");summary.replaceChildren();
      const r=this.data?.geography.regions.find(r=>r.request_id===this.selected);if(!r)return;
      const [x0,y0,x1,y1]=bounds(r.geometry_m),cx=(x0+x1)/2,cy=(y0+y1)/2;
      const factor=Math.min(680/Math.max(x1-x0,1),290/Math.max(y1-y0,1))*this.zoom;
      const viewportScale=this.svg.getScreenCTM()?.a||1,font=Math.max(12,12/viewportScale),marker=Math.max(7,7/viewportScale);
      const project=([x,y])=>[400+(x-cx)*factor+this.pan[0],200-(y-cy)*factor+this.pan[1]];
      const defs=svg("defs",{},this.svg),pattern=svg("pattern",{id:"geo-grid",width:40,height:40,patternUnits:"userSpaceOnUse"},defs);
      svg("path",{d:"M 40 0 L 0 0 0 40",fill:"none",stroke:"#244050","stroke-width":0.6},pattern);
      svg("rect",{width:800,height:400,fill:"url(#geo-grid)"},this.svg);
      svg("path",{d:path(r.geometry_m,project),fill:"#83bcff","fill-opacity":0.04,stroke:"#a2b5c6","stroke-width":2,"fill-rule":"evenodd","data-layer":"aoi"},this.svg);
      const original=r.coverage,qualityToggle=document.getElementById("map-usable");qualityToggle.disabled=!original?.usable;if(qualityToggle.disabled)qualityToggle.checked=false;const qualityMode=qualityToggle.checked;const coverage=qualityMode?{...original,...original.usable}:original;
      for(const [key,id,colour] of [["acquired","map-acquired","#73b9ff"],["delivered","map-delivered","#74e9c0"]]){
        const layer=coverage?.[key];if(layer?.has_evidence&&layer.covered_area_m2>0&&document.getElementById(id).checked){
          svg("path",{d:path(layer.geometry_m,project),fill:colour,"fill-opacity":key==="delivered"?0.5:0.3,stroke:colour,"stroke-width":1,"fill-rule":"evenodd","data-layer":key},this.svg);
        }
      }
      if(coverage?.acquired.remaining_area_m2>0&&document.getElementById("map-remaining").checked){svg("path",{d:path(coverage.acquired.remaining_geometry_m,project),fill:"#ffab91","fill-opacity":0.22,stroke:"#ffab91","stroke-width":1,"fill-rule":"evenodd","data-layer":"remaining"},this.svg);}
      if(r.tile_geometry_m)svg("path",{d:path(r.tile_geometry_m,project),fill:"none",stroke:"#ffd084","stroke-width":2,"stroke-dasharray":"6 4","fill-rule":"evenodd","data-layer":"tile"},this.svg);
      document.getElementById("coverage-status").textContent=coverage?`На t=${this.data.observation.native.time_sec.toFixed(2)} с · ${coverage.acquired.has_evidence?"Есть завершённая съёмка":"Нет завершённой съёмки"} · ${coverage.delivered.has_evidence?"Есть подтверждённая доставка":"Нет подтверждённой доставки"}. ${qualityMode?"Пригодное покрытие по объявленным sampled quality evidence":"Геометрическое покрытие; качество и успех заявки проверяются отдельно"}.`:"Публичная телеметрия покрытия не включена.";
      if(this.data.observation.adaptive){const a=this.data.observation.adaptive,p=a.proposals[r.request_id];document.getElementById("coverage-status").textContent+=` Заявок создано: ${a.patches.length} / ${a.max_patches}. Пересъёмка: ${p?.reason||"—"}${p?.basis_kind?" · основа: "+p.basis_kind:""}.`;}
      const [tx,ty]=project([r.target.x_m,r.target.y_m]);
      svg("path",{d:`M ${tx-marker} ${ty} H ${tx+marker} M ${tx} ${ty-marker} V ${ty+marker}`,stroke:"#fff","stroke-width":2,"vector-effect":"non-scaling-stroke"},this.svg);
      const north=svg("text",{x:780,y:32,fill:"#a9c1d4","font-size":font,"text-anchor":"end"},this.svg);north.textContent="Y ↑";
      // The scale is computed from the same native metre coordinates as the path.
      const desired=120/factor,power=10**Math.floor(Math.log10(desired)),mantissa=desired/power;
      const metres=(mantissa>=5?5:mantissa>=2?2:1)*power,pixels=metres*factor;
      svg("path",{d:`M 24 354 V 362 H ${24+pixels} V 354`,fill:"none",stroke:"#bdd7e9","stroke-width":2},this.svg);
      const label=svg("text",{x:24,y:383,fill:"#bdd7e9","font-size":font},this.svg);label.textContent=metres>=1000?`${metres/1000} км`:`${metres} м`;
      if(original){for(const [title,value] of [["Снято (история)",original.acquired.has_evidence?`${(original.acquired.fraction*100).toFixed(2)}%`:"Нет данных"],["Доставлено (ACK)",original.delivered.has_evidence?`${(original.delivered.fraction*100).toFixed(2)}%`:"Нет ACK"],["Требуется",`${(original.required_fraction*100).toFixed(2)}%`],["Footprint samples",String(original.acquired.sample_count)],[qualityMode?"Остаток пригодного":"Остаток геометрии",`${(coverage.acquired.remaining_area_m2/1e6).toFixed(3)} км²`]]){const item=make("div","",summary);make("small",title,item);make("strong",value,item);}}
      if(original?.usable){for(const [title,value] of [["Пригодно снято",original.usable.acquired],["Пригодно ACK",original.usable.delivered]]){const item=make("div","",summary);make("small",title,item);make("strong",`${(value.fraction*100).toFixed(2)}%`,item);}}
      for(const [title,value] of [["Площадь",`${(r.area_m2/1e6).toFixed(3)} км²`],["Точка наведения",`${r.target.lat_deg.toFixed(5)}°, ${r.target.lon_deg.toFixed(5)}°`],["Anchor LAEA",`${r.anchor.lat_deg.toFixed(5)}°, ${r.anchor.lon_deg.toFixed(5)}°`]]){const item=make("div","",summary);make("small",title,item);make("strong",value,item);}
    }
  }
  globalThis.MissionGeography=MissionGeography;
  if(typeof module!=="undefined")module.exports={rings,bounds,path};
})();
