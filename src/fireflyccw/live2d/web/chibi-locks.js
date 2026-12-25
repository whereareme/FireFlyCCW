"use strict";

// The outer curls share their registration with the front portrait. Each
// row gives the clear hair limits (left, right) above a sleeve or cuff.
window.createChibiLocks=function({c,grad,path}){
  const limits={
    //          700     760     820     880     920     950    990
    default:[408,683, 397,705, 361,743, 309,790, 279,808, 264,824, 249,851],
    jk:     [408,683, 405,700, 380,720, 341,750, 308,777, 294,794, 281,800],
    maid:   [410,691, 411,701, 377,731, 353,748, 318,786, 279,820, 254,838],
    winter: [399,700, 388,714, 375,719, 329,758, 296,790, 254,830, 241,846],
    home:   [410,682, 410,701, 377,728, 318,782, 285,807, 271,819, 257,831],
    holiday:[410,685, 402,710, 382,733, 334,769, 296,810, 266,828, 250,844],
    pajama: [410,690, 406,697, 371,731, 328,758, 302,790, 278,810, 257,834]
  };
  const shades=["#9c8aa6","#b5a3ba","#b19fb7","#ae9fba","#aaa6bc","#9bb8b9"];
  const cache=new Map();
  function extract(key,ref){
    const cached=cache.get(key);
    if(cached?.ref===ref)return cached;
    const layers=[0,1].map(i=>{
      const a=document.createElement("canvas");
      a.width=410;a.height=680;
      const g=a.getContext("2d"),x=i?676:0;
      g.translate(-x,-500);
      // Stop inside the lavender shadow, leaving room for the moving
      // nape to continue the curl where the master hand occludes it.
      const mask=new Path2D(i?
        "M1086 655H911L901 640L881 571L859 554L825 518H776L747 630L704 677":
        "M0 598H209L215 551L237 518H301L342 602L392 655");
      const rows=[700,760,820,880,920,950,990];
      rows.forEach((y,j)=>mask.lineTo(limits[key][j*2+i],y));
      mask.lineTo(i?846:239,1028);
      mask.lineTo(i?848:237,1084);
      mask.lineTo(i?829:255,1123);
      mask.lineTo(i?1086:0,1123);
      mask.closePath();
      g.clip(mask);g.drawImage(ref,x,500,410,680,x,500,410,680);
      // Feather the cut inward into the shadow behind the animated arms.
      g.globalCompositeOperation="source-atop";
      const seam=new Path2D();
      seam.moveTo(i?700:412,770);
      for(let j=2;j<rows.length;j++)seam.lineTo(limits[key][j*2+i],rows[j]);
      seam.lineTo(i?846:239,1028);seam.lineTo(i?848:237,1072);
      const shadow=g.createLinearGradient(0,526,0,1080);
      shades.forEach((v,j)=>shadow.addColorStop(j/(shades.length-1),v+"38"));
      g.strokeStyle=shadow;
      for(let w=2;w<=40;w+=4){g.lineWidth=w;g.stroke(seam)}
      return a;
    });
    const kit={ref,leftHair:layers[0],rightHair:layers[1]};
    cache.set(key,kit);
    return kit;
  }

  const clamp=x=>Math.min(1,Math.max(0,x));
  return function drawLocks(p,key){
    const {leftHair,rightHair}=extract(key,p.reference);
    const turn=p.roll+p.tilt,tuck=clamp(p.peek);
    const drift=115*p.wind-175*p.hair-33*p.yaw+151*turn;
    const lift=26*Math.abs(p.wind)+24*p.sit+8*p.pitch;
    const time=(p.time??p.t??0)*4.1;
    const curl=(side,t)=>{
      const wave=Math.sin(time-2*t+side*.6)*(6+12*Math.abs(p.wind));
      return [(drift+wave+side*12*p.sit)*t*t,
        -(lift+side*155*Math.sin(turn))*t*t];
    };

    // Extend the occluded inner coils behind the shoulders. Their endpoints
    // follow the same displacement as the visible mint curls.
    function nape(x,y){
      const t=clamp((y-520)/630);
      const [dx,dy]=curl((x-543)/310,t);
      const gather=clamp((y-685)/340)*tuck;
      return [x+dx+(665-x)*.49*gather,y+dy-(y-751)*.67*gather];
    }
    const fill=grad(526,1080,...shades);
    path("M278 536H812Q"+nape(806,754)+" "+nape(874,875)+
      "Q"+nape(934,1048)+" "+nape(855,1095)+
      "Q"+nape(802,1078)+" "+nape(769,1019)+
      "Q"+nape(745,1067)+" "+nape(695,1066)+
      "Q"+nape(561,992)+" "+nape(415,1050)+
      "Q"+nape(345,1077)+" "+nape(315,1019)+
      "Q"+nape(283,1077)+" "+nape(230,1095)+
      "Q"+nape(161,1048)+" "+nape(215,875)+
      "Q"+nape(279,741)+" 278 536Z",fill,"#412639",7);
    let innerEdge;
    if(tuck){
      // Once the nape gathers under the shoulder, the inner edge of
      // the left curl is exposed all the way down to the mint tip.
      const strand=(x,y)=>{
        const [dx,dy]=curl(-1,clamp((y-520)/630));
        return [x+dx,y+dy];
      };
      c.save();c.globalAlpha*=Math.min(1,tuck*6);
      innerEdge="M"+strand(229,1095)+"C"+strand(353,1053)+" "+strand(225,981)+" "+strand(310,866);
      path(innerEdge+"Q"+strand(336,819)+" "+strand(405,763)+"L"+strand(308,720)+"L"+strand(185,961)+"Z",
        fill,null);
      c.restore();
    }
    const m=c.getTransform();
    const height=52.5+Math.max(.75,1.55/Math.hypot(m.c,m.d));
    for(const side of [-1,1]){
      const image=side<0?leftHair:rightHair,x=side<0?0:676;
      let dx=0,dy=0;
      for(let j=0;j<12;j++){
        const y=520+j*52.5;
        const [nx,ny]=curl(side,(j+1)/12);
        c.save();
        c.transform(1,0,(nx-dx)/52.5,1+(ny-dy)/52.5,x+dx,y+dy);
        c.drawImage(image,0,y-500,410,height,0,0,410,height);
        c.restore();
        dx=nx;dy=ny;
      }
    }
    if(innerEdge){
      c.save();c.globalAlpha*=tuck;
      path(innerEdge,null,"#412639",6);
      c.restore();
    }
  };
};

