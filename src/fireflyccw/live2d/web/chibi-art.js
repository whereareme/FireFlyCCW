"use strict";

// The model is drawn in local units, with the neck at (0,0) and soles at 208.
// Each articulated part has its own outline, shadows and highlights.
window.createChibiArt = function (c) {
  const ink="#422d3e", fine="#765974", white="#fffafa", skin="#ffebe2", gold="#ffcb52";
  const {sin,cos,PI,abs}=Math;
  const shapes=new Map();
  function paint(p,fill,stroke,width) {
    if(fill){c.fillStyle=fill;c.fill(p)}
    if(stroke && width){c.lineWidth=width;c.strokeStyle=stroke;c.stroke(p)}
  }
  function path(d,fill,stroke=ink,w=2.3) {
    if(d instanceof Path2D){paint(d,fill,stroke,w);return d}
    let p=shapes.get(d);
    if(p){
      shapes.delete(d);
      shapes.set(d,p);
    }else{
      p=new Path2D(d);
      if(shapes.size>=512)shapes.delete(shapes.keys().next().value);
      shapes.set(d,p);
    }
    paint(p,fill,stroke,w);
    return p;
  }
  function line(d,color=ink,w=2){path(d,null,color,w)}
  function oval(x,y,rx,ry,fill,stroke=null,w=2,rotation=0){
    const p=new Path2D();p.ellipse(x,y,rx,ry,rotation,0,PI*2);paint(p,fill,stroke,w);
  }
  function box(x,y,w,h,r,fill,stroke=ink,sw=2){
    const p=new Path2D();p.roundRect(x,y,w,h,r);paint(p,fill,stroke,sw);
  }
  function grad(y,end,...colors){
    const g=c.createLinearGradient(0,y,0,end);
    colors.forEach((v,i)=>g.addColorStop(i/(colors.length-1),v));return g;
  }
  function at(x,y,r,draw,sx=1,sy=sx){
    c.save();c.translate(x,y);c.rotate(r);c.scale(sx,sy);draw();c.restore();
  }
  function pair(draw){draw(1);at(0,0,0,()=>draw(-1),-1,1)}
  function bow(x,y,r,size,base,glow,core=glow){
    at(x,y,r,()=>{
      pair(()=>{
        path("M1 2L8 26 21 19 10 0Z",base);
        path("M0 0C7 -12 23 -15 23 -9Q24 2 20 10Q10 11 0 3Z",base);
        path("M4 0Q11 -8 20 -8L16 -5 19 -3Z",glow,null);
        line("M6 2L14 4","#46223b66",1.7);
      });
      oval(0,1,6,6,core,ink);oval(-1,-1,2.7,1.8,white);
    },size);
  }
  function spark(x,y,r,color){
    at(x,y,0,()=>path("M0 -10Q1 -1 7 0Q1 1 0 10Q-1 1 -7 0Q-1 -1 0 -10",color,null),r/10);
  }
  function heart(x,y,size,color){
    at(x,y,0,()=>path("M0 8C-19 -4 -6 -15 0 -7C6 -15 19 -4 0 8",color,null),size/10);
  }
  function frill(x,y,w,r,base=white){
    at(x,y,r,()=>{
      const n=Math.round(w/9);
      for(let i=0;i<=n;i++)oval(-w/2+w*i/n,0,7,7,base,ink,2.6);
      for(let i=0;i<=n;i++)oval(-w/2+w*i/n,-1,7,6.5,base);
    });
  }
  function accessories(p) {
    if(p.sweat>.01)at(-66,-80,0,()=>{
      path("M0 -14Q-19 10 0 12Q15 10 0 -14","#89d1e6",white,2);oval(-3,2,2,3,white);
    },p.sweat);
    // Eye centres in the master average (550,524). At their depth the
    // portrait's 78/22 projection moves them about 20/6 neck units.
    if(p.glasses>.01)at(2+20*p.yaw,-49+6*p.pitch,-.04,()=>{
      c.globalAlpha*=Math.min(1,p.glasses*1.5);
      pair(()=>{
        path("M1 -10Q22 -18 59 -12L60 -6 55 -3C54 29 10 27 6 4L1 -4Z",grad(-8,15,"#241f3a","#534d70"),ink,3);
        path("M13 -8L31 -10 14 6Z M27 4L39 -10 45 -10 25 11Z","#fff5",null);
      });
      line("M-10 -7L10 -7",ink,5);spark(50,-10,5+3*sin(p.time*8),white);
    },1.08,1.02);
  }
  const api={c,ink,fine,white,skin,gold,path,line,oval,box,grad,at,pair,bow,spark,heart,frill};
  const portrait=window.createChibiPortrait(api);
  const clothes=window.createChibiClothes(api);
  const prop=window.createChibiProps(api);
  function accents(p) {
    if(p.glow>.01){
      for(let i=0;i<12;i++){
        const u=(p.time*.52+i*.383)%1;
        const x=(i%2?1:-1)*(105+48*sin(i*8+u*2));
        spark(x,135-u*265,p.glow*sin(PI*u)*12,i%3?"#ffcc62":"#7defd4");
      }
    }
    if(p.hearts>.01)for(let i=0;i<3;i++){
      const u=(p.time*.6+i*.38)%1;
      heart((i===1?-1:1)*(100+25*u),-40-105*u,p.hearts*11*sin(PI*u),"#fc8096");
    }
    if(p.idea>.01)at(-113,-121,-.3,()=>{
      path("M-6 -15L4 -15 1 3 -4 3Z","#ffb144",white,2);oval(-2,10,4,4,"#ffb144",white);
    },p.idea);
    if(p.firefly){
      const side=p.firefly;
      const x=abs(side)===2?65*sin(3*p.time):side*(171+10*sin(3*p.time));
      const y=abs(side)===2?(side<0?-203:174)+9*sin(5*p.time):-40+35*cos(3*p.time);
      for(const r of [25,17,10,5])oval(x,y,r,r,r===5?"#ffffbb":"#65fcdc40");
      for(const d of [-1,1])oval(x+6*d,y-6,4,5+2*sin(24*p.time),"#edffffcf");
    }
  }
  return function draw(key,p){
    // On a direct switch, duck behind the old edge before emerging at the new one.
    if(p.peek>0 && p.ledge>0){
      const edge=p.peek-p.ledge;
      if(!edge)return;
      p={...p,peek:Math.max(0,edge),ledge:Math.max(0,-edge)};
    }
    // The head leans past the jamb. Rotate both shoulders with the chest,
    // inverse-mapping the wrist targets so the grip stays on the fixed edge.
    const lean=p.peek*(2-p.peek), angle=-.38*lean, tuck=27*lean;
    function inBody(draw){
      if(lean)at(tuck,0,angle,draw);
      else draw();
    }
    function localArm([x,y,shape,tilt=0,...rest]){
      return [(x-tuck)*cos(angle)+y*sin(angle),y*cos(angle)-(x-tuck)*sin(angle),
        shape,tilt-angle,...rest];
    }
    p.reference=window.chibiReferences[key];
    let body=p;
    if(lean){
      const [x,y,...hand]=p.leftArm;
      const left=[x+(-35-x)*lean,y+(26+p.headY-y)*lean,...hand];
      body={...p,leftArm:localArm(left),rightArm:localArm(p.rightArm),
        headX:p.headX*(1-lean)};
    }
    c.imageSmoothingQuality="high";
    c.lineCap="round";c.lineJoin="round";
    function front(){
      at(p.headX,p.headY,p.tilt,()=>{
        if(p.rear>0)portrait.rear(key,p);
        else{
          portrait.face(key,p,false);
          accessories(p);
        }
      });
    }
    c.save();
    // Qt anchors the jamb and sill at canvas (318, 284). Move the figure
    // behind those fixed edges, easing to zero offset at full contact.
    const clipRight=p.peek>0?38:280, sill=p.ledge>0?28:212;
    const x=p.x+(p.peek>0?186*(1-p.peek)**2:0);
    const y=p.y+(p.ledge>0?212*(1-p.ledge)**2.5:0);
    const overEdge=side=>p.ledge>0 || (p.peek>0 && side===1);
    if(p.ledge>0 || p.peek>0){
      const clip=new Path2D();
      clip.rect(-280,-256,clipRight+280,sill+256);
      c.clip(clip);
    }
    at(x,y,p.roll,()=>{
      if(!p.motion){
        // Keep every contact seam intact when the entire figure is at rest.
        portrait.face(key,p,true);
        accents(p);
        return;
      }
      at(p.headX,p.headY,p.tilt,()=>{
        portrait.hair(p,key);
      });
      if(p.seat>.01)at(0,84,0,()=>{
        c.globalAlpha*=p.seat;box(-56,-2,112,5,2.5,"#78a8b252","#486c7a5c",1.1);
      });
      const far=p.turn>0?1:-1;
      const order=[far,-far];
      const writing=p.prop==="draw"||p.prop==="write";
      const holding=!!p.prop && p.weight>.001;
      // Both sleeves stay behind objects held by their edges. Only the
      // working arm reaches onto the writing surface or keyboard.
      const working=holding && (writing||p.prop==="code");
      // A raised wrist can pass the cheek at any horizontal position.
      // Only the forearm and hand move above the face, never the shoulder.
      const arms=order.map(side=>{
        const [wx,wy,shape]=side<0?p.leftArm:p.rightArm;
        const behind=side===far && abs(p.turn)>.48;
        const face=!behind && !lean && (holding || wy<32);
        // Let a resting wrist sway across the side seam without swapping
        // the whole sleeve between the front and back of the torso.
        const full=!behind && (side===-far && abs(p.turn)>.35 ||
          side*wx<54 || (shape==="relax" && wy>54) || holding || face || lean);
        return {side,full,face,above:face && working && side===1};
      });
      function arm({side,forearm,face}){
        forearm();
        if(!overEdge(side) && !(holding && face))clothes.hand(key,body,side);
      }
      // Paint each sleeve once, far to near. Only prop grips and edge
      // contacts need their own hand pass above the object being held.
      inBody(()=>{
        for(const a of arms){
          a.forearm=clothes.upperArm(key,body,a.side);
          if(!a.full)arm(a);
        }
        const legs=p.seat>0?{...body,sit:p.sit-.68*p.seat}:body;
        if(p.sit>0)clothes.trousers(key,body);
        const inset=14*Math.max(0,abs(p.turn)-.32);
        for(const side of order){
          if(inset)at(-side*inset,0,0,()=>clothes.leg(key,legs,side));
          else clothes.leg(key,legs,side);
        }
        clothes.torso(key,body);
        for(const a of arms)if(a.full&&!a.face)arm(a);
      });
      if(!p.back)front();
      for(const a of arms)if(a.face&&!a.above)arm(a);
      if(holding){
        prop(p,false);
        for(const a of arms)if(a.above)arm(a);
        if(writing)prop(p,true);
        for(const {side,face} of arms)if(face&&!overEdge(side))clothes.hand(key,body,side);
      }
      if(p.back)front();
      accents(p);
    });
    c.restore();
    if(p.ledge>0)at(0,sill,0,()=>{
      c.globalAlpha*=p.ledge;
      const shadow=c.createLinearGradient(-136,0,136,0);
      shadow.addColorStop(0,"#28364000");
      shadow.addColorStop(.5,"#28364066");
      shadow.addColorStop(1,"#28364000");
      box(-136,0,272,2,1,shadow,null);
    });
    // Only let the fingers overlap the frame as the wrists reach it.
    const grip=Math.max(p.peek,p.ledge);
    if(grip>.87)at(x,y,p.roll,()=>{
      c.globalAlpha*=Math.min(1,(grip-.87)/.1);
      inBody(()=>{
        if(overEdge(-1))clothes.hand(key,body,-1);
        clothes.hand(key,body,1);
      });
    });
  };
};
