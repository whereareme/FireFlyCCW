"use strict";

// The front portrait already includes every permanent ornament.
window.createChibiRibbons=function({c}){
  const parts=new WeakMap();
  function cut(ref,x,y,w,h,outline){
    const a=document.createElement("canvas");
    a.width=w;a.height=h;
    const g=a.getContext("2d");
    g.translate(-x,-y);g.clip(new Path2D(outline));
    g.drawImage(ref,x,y,w,h,x,y,w,h);
    return a;
  }

  function under(key,p){
    // The profile and back share a bare crown. Bring the outfit's
    // headpiece around it once the front portrait is out of view.
    const turned=p.rear>=.29;
    if(turned && key==="maid"){
      let lace=parts.get(p.reference);
      if(!lace){
        lace=cut(p.reference,223,0,625,320,
          "M229 306Q228 264 249 254Q234 224 268 186L298 164L288 145L331 83L374 83L381 44L426 21H610L675 30L718 79Q784 91 789 151L840 188V262L790 290Q551 41 286 296Z");
        parts.set(p.reference,lace);
      }
      c.drawImage(lace,223,6);
    }
    const amount=key==="pajama" ? Number(turned) : p.cat;
    if(!(amount>.01))return;
    const ref=window.chibiReferences.pajama;
    let ears=parts.get(ref);
    if(!ears){
      ears=[
        cut(ref,190,10,260,280,"M190 10H449V87Q316 141 240 281H190Z"),
        cut(ref,640,10,240,280,"M640 10H880V140L830 275Q764 145 640 87Z")
      ];
      parts.set(ref,ears);
    }
    const time=p.time??p.t??0;
    ears.forEach((image,i)=>{
      const x=i?640:190,root=i?768:311;
      const twitch=Math.sin(time*5+i)*Math.max(0,Math.cos(time*2.4))**6;
      c.save();
      const spread=turned ? 1-.83*Math.sin(Math.PI*p.rear) : 1;
      c.translate(543+(root-543)*spread+55*p.yaw,216+16*p.pitch+150*(1-amount));
      c.rotate(.052*twitch+.18*p.hair+.026*p.wind);
      c.scale(.65+.35*spread,amount);
      c.drawImage(image,x-root,-206);
      c.restore();
    });
  }

  // Only the back view needs a separate copy of the barrette. The turn
  // supplies its position and reverses it when it reaches the far temple.
  const barrettes=new WeakMap();
  function over(key,p){
    if(!(p.rear>0))return;
    let ribbon=barrettes.get(p.reference);
    if(!ribbon){
      const base=key==="holiday"?
        "L889 481Q865 501 838 480Q818 458 832 430L814 473L781 447L806 405Q757 420 773 351Q781 325 837 348":
        "L865 405Q854 367 837 344";
      const top=key==="pajama" ? "M879 80H1015V653" : "M814 80H1015V653";
      ribbon=cut(p.reference,755,80,260,585,
        top+"H906L895 565L884 487"+base+"Q813 284 830 241Z");
      barrettes.set(p.reference,ribbon);
    }
    c.drawImage(ribbon,755,80);
  }
  return {under,over};
};

