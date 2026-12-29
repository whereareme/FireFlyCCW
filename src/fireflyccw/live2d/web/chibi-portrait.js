"use strict";

// These are the seven transparent masters, registered to the same neck pivot.
// Share decoded images across live instances and frame exports.
(() => {
  const sources={
    default:"/chibi-static-default.png", jk:"/chibi-static-jk.png",
    maid:"/chibi-static-maid.png", winter:"/chibi-static-winter.png",
    home:"/chibi-static-home.png", holiday:"/chibi-static-holiday.png",
    pajama:"/chibi-static-pajama.png",
  };
  let pending;
  window.loadChibiReferences=()=>pending??=Promise.all(Object.entries(sources).map(async ([key,url])=>{
    const image=new Image();
    image.src=url;
    await image.decode();
    return [key,image];
  })).then(entries=>window.chibiReferences=Object.fromEntries(entries)).catch(error=>{
    pending=null;throw error;
  });
})();

window.createChibiPortrait=function({c,at,line,path,oval,white,grad}){

  const ease=(v,a,b)=>{
    const x=Math.max(0,Math.min(1,(v-a)/(b-a)));
    return x*x*(3-2*x);
  };
  const tones={
    pajama:['#fdeee9','#fdded5'],default:['#fdebe4','#fdd3c6'],
    jk:['#fdece4','#fdd5ca'],maid:['#fdebe4','#fed5ca'],
    winter:['#fdece7','#fad6cd'],home:['#fdece5','#fdd7c9'],
    holiday:['#fdede6','#fdd9ce']
  };
  function layer(fn){
    at(0,0,0,()=>{c.translate(-543,-685);fn()},.28);
  }
  const locks=window.createChibiLocks({c,grad,path});
  const ribbons=window.createChibiRibbons({c});
  function hair(p,key){
    layer(()=>{locks(p,key);ribbons.under(key,p)});
  }

  function surface(width,height){
    const a=document.createElement("canvas");
    a.width=width;a.height=height;
    return a.getContext("2d");
  }

  // Master-space masks. The two lash wings actually cross the hairline.
  // Keep their tiny intersections separate from the overlying fringe.
  const sockets=[
    new Path2D("M326 524L346 515L353 505L348 488L367 485L370 469L390 472Q424 440 469 455L505 512Q507 559 478 574Q431 586 389 579Q357 567 343 536Z"),
    new Path2D("M604 492L616 451Q651 435 699 454L714 464L730 464L725 475L751 496L769 505L747 525Q733 556 709 566Q676 577 631 569Q598 545 604 492Z")
  ];
  const apertures=[
    new Path2D("M367 531C394 487 448 471 482 506Q504 539 472 567Q392 595 367 531Z"),
    new Path2D("M616 509C638 467 703 477 731 517Q715 576 636 564Q610 547 616 509Z")
  ];
  const fringe=new Path2D(
    "M320 354H436Q407 425 340 508L320 513Z "+
    "M608 342C638 404 690 452 752 486L766 478V340H608Z "+
    "M429 342H612C626 401 627 462 597 528L594 474Q586 528 547 556L558 514Q526 490 506 468L541 536L520 525L505 512L493 500L481 486L470 470L458 450L447 428Q434 391 429 342Z"
  );
  // Draw both immutable layers straight from the decoded PNG. Copying
  // one canvas into the other forces an early raster flush in Chromium.
  function headLayer(ref,cut,offset){
    const layer=surface(1086,696);
    layer.save();layer.translate(offset,0);layer.clip(cut);
    layer.drawImage(ref,0,0,1086,696,-offset,0,1086,696);
    layer.restore();
    return layer;
  }
  const kits=(window.__chibiPortraitKits ??= new Map());
  function getRasterKit(key,ref){
    const cached=kits.get(key);
    if(cached?.ref===ref)return cached;
    const offset=key==="maid"?6:key==="jk"?2:0;
    // Follow the undersides of the temples, jaw ink and right lock. The
    // inverted notch on the right separates the nape from the navy tails.
    const cut=new Path2D("M110 0H1010V653H906L895 565L887 522Q881 561 852 588Q865 535 849 518"+
      "C828 598 779 661 686 676Q711 652 723 613"+
      "C684 671 596 695 524 688Q413 682 375 632"+
      "Q322 639 285 614L287 626Q242 612 217 551L209 587H110Z");
    const kit={ref,offset,cut,frontHead:headLayer(ref,cut,offset).canvas};
    kits.set(key,kit);
    return kit;
  }

  // Lazily prepare the two small sockets. These traced masks avoid pixel
  // readback (and the GPU sync it causes) even on the first blink.
  function separateEyes(kit,key){
    if(kit.skinFace)return;
    const {ref,offset,cut}=kit;
    const skin=headLayer(ref,cut,offset),bangs=surface(456,231);
    skin.translate(offset,0);
    bangs.translate(-320,-340);bangs.clip(fringe);
    bangs.drawImage(ref,320+offset,340,456,231,320,340,456,231);
    kit.bangsOverEyes=bangs.canvas;
    kit.eyes=sockets.map((mask,i)=>{
      const x=i?575:325,y=i?425:430;
      const patch=surface(195,175);
      patch.drawImage(ref,x+offset,y,195,175,0,0,195,175);
      skin.save();skin.clip(mask);
      const tone=skin.createLinearGradient(0,445,0,584);
      tone.addColorStop(0,"#ffede6");tone.addColorStop(.63,tones[key][0]);
      tone.addColorStop(1,tones[key][0]);
      skin.fillStyle=tone;skin.fillRect(x,y,195,175);
      const tint=skin.createRadialGradient(i?685:414,589,0,i?685:414,589,68);
      tint.addColorStop(0,tones[key][1]+"86");tint.addColorStop(1,tones[key][1]+"00");
      skin.fillStyle=tint;skin.fillRect(x,y,195,175);
      const edge=new Path2D(i?"M751 477Q749 526 718 577H782V477Z":
        "M332 482Q341 533 366 576H314V482Z");
      skin.fillStyle="#e9e3e6";skin.fill(edge);
      skin.strokeStyle="#41232b";skin.lineWidth=4;skin.stroke(edge);
      skin.restore();
      return {x,y,image:patch.canvas,mask,aperture:apertures[i]};
    });
    kit.skinFace=skin.canvas;
  }

  // Fade the displacement to zero before the two lids. The central
  // highlights move at full resolution, while the sclera takes up the slack.
  const pupil=surface(144,106);
  const softness=pupil.createLinearGradient(0,0,0,106);
  softness.addColorStop(0,"#0000");softness.addColorStop(.22,"#000");
  softness.addColorStop(.70,"#000");softness.addColorStop(.92,"#0000");
  function gaze(g,eye,i,gx,gy){
    if(!gx&&!gy)return;
    const x=i?600:370,y=i?479:487;
    const xs=i?[12,44,81,122]:[10,54,92,128];
    const ys=[0,31,53,97];
    pupil.clearRect(0,0,144,106);
    for(let row=0;row<3;row++){
      const v=ys[row],h=ys[row+1]-v,dy=row?gy:0;
      const sy=1+((row===2?0:gy)-dy)/h;
      for(let col=0;col<3;col++){
        const u=xs[col],w=xs[col+1]-u,dx=col?gx:0;
        const sx=1+((col===2?0:gx)-dx)/w;
        pupil.drawImage(eye.image,x+u-eye.x,y+v-eye.y,w+1,h+1,u+dx,v+dy,(w+1)*sx,(h+1)*sy);
      }
    }
    pupil.globalCompositeOperation="destination-in";
    pupil.fillStyle=softness;pupil.fillRect(0,0,144,106);
    pupil.globalCompositeOperation="source-over";
    g.save();g.clip(eye.aperture);g.drawImage(pupil.canvas,x,y);g.restore();
  }

  function brow(g,i,b){
    const amount=ease(Math.abs(b),.2,.52);
    if(!amount)return;
    g.save();g.globalAlpha*=amount;
    // The faint ends are painted into the silver hair. Confine the
    // expression change to exposed skin between the two fringe edges.
    g.clip(new Path2D(i?"M619 363Q638 392 664 415H619Z":"M399 416Q418 388 433 357L450 418Z"));
    const shade=g.createLinearGradient(i?619:411,0,i?650:442,0);
    shade.addColorStop(0,"#f9d7c8");shade.addColorStop(.35,"#fdece5");
    shade.addColorStop(.72,"#fdece5");shade.addColorStop(1,"#f8d1bd");
    g.fillStyle=shade;
    g.fill(new Path2D(i?"M612 384Q636 380 664 393L664 404Q640 393 612 398Z":
      "M396 405Q426 389 451 394V406Q424 403 396 415Z"));
    g.fillStyle="#754238";
    const y=(i?391:400)+16*b;
    g.fill(new Path2D(i?
      "M604 "+(y+4)+"Q630 "+(y-13)+" 677 "+(407-9*b)+"Q634 "+(y-4)+" 604 "+(y+4):
      "M465 "+(y+3)+"Q432 "+(y-15)+" 385 "+(413-9*b)+"Q433 "+(y-4)+" 465 "+(y+3)));
    g.restore();
  }

  function ellipse(g,x,y,rx,ry,color){
    g.beginPath();g.ellipse(x,y,rx,ry,0,0,2*Math.PI);
    g.fillStyle=color;g.fill();
  }
  function lid(g,settle,joy,squeeze,arch,wide,depth,drawIris){
    // Local x points toward the temple. Flatten the arch before settling
    // into a resting lid, smile or tight pinch.
    const rest=1-joy-squeeze;
    const y=(blink,sleep,smile,cry)=>blink*(1-settle)+settle*(rest*sleep+joy*smile+squeeze*cry);
    const pinch=settle*squeeze;
    const wing=(blink,sleep,smile,cry,dy)=>y(blink,sleep,smile,cry)+dy*arch-5*wide;
    const outer=wing(6,-1,12,-15,47);
    const rim=path=>path.bezierCurveTo(21,y(3,22,-8,-9)-8*arch,
      -17,y(6,20,-8,1)-10*arch,-44,y(5,-2,19,4)+24*arch);
    if(drawIris){
      // Leave the socket's skin gradient exposed above the lash. Use its
      // lower edge for the clip too, overlapping by one pixel under the ink.
      const opening=new Path2D();
      opening.moveTo(44,outer);rim(opening);
      opening.bezierCurveTo(-44,5+depth,44,5+depth,44,outer);
      g.save();g.translate(0,-1);g.clip(opening);
      g.save();drawIris();g.restore();
      // A faint lower rim replaces the painted one as the lower lid rises.
      g.globalAlpha*=1-ease(depth,30,45);
      g.strokeStyle="#ad504454";g.lineWidth=3;g.stroke(opening);
      g.restore();
    }
    const lash=g.createLinearGradient(0,-20,0,20);
    lash.addColorStop(0,"#230f17");lash.addColorStop(.55,"#29111a");lash.addColorStop(1,"#3a1a24");
    g.fillStyle=lash;
    g.shadowColor="rgba(168,92,92,.14)";g.shadowBlur=5;g.shadowOffsetY=2;
    g.beginPath();
    g.moveTo(-46,y(2,-6,17,-2)+24*arch);
    g.bezierCurveTo(-32,y(-10,0,-17,-13)-2*arch,-1,y(-14,1,-33,-24)-6*arch,31,wing(-7,-8,-15,-27,6));
    g.quadraticCurveTo(37,wing(-6,-10,-12,-28,11),40,wing(-5,-13,-8,-28,16));
    // Short upturned lashes with a broad base at the outer corner.
    g.quadraticCurveTo(45,wing(-5,-15,-7,-28,19),49-5*arch,wing(-10,-21,-13,-31,11));
    g.quadraticCurveTo(49,wing(-6,-15,-7,-26,24),46+3*arch,wing(-3,-11,-3,-23,27));
    g.quadraticCurveTo(51+10*arch,wing(-2,-11,0,-24,49),56+15*arch,wing(-5,-16,-3,-26,50));
    g.quadraticCurveTo(54+5*arch,wing(3,-7,8,-17,51),44,outer);
    rim(g);
    g.quadraticCurveTo(-48,y(6,-6,23,2)+24*arch,-46,y(2,-6,17,-2)+24*arch);
    g.closePath();
    if(pinch){
      // Open the two arms of the pinch from the same inner corner.
      g.save();g.translate(0,y(5,-2,19,4));g.scale(1,pinch);
      g.moveTo(-44,0);
      g.quadraticCurveTo(-36,-10,-12,-5);
      g.bezierCurveTo(14,0,53,0,46,16);
      g.bezierCurveTo(43,26,-21,12,-44,0);
      g.closePath();g.restore();
    }
    g.fill();
  }

  function tears(g,p,i,joy,squeeze,opening,settle){
    g.save();g.globalAlpha*=Math.max(p.tears,squeeze);
    g.translate(29-7*settle,4+56*opening+settle*(8-12*joy+8*squeeze));
    const tilt=settle*(.36*joy-.24+.14*squeeze);
    g.rotate(tilt);
    g.fillStyle="#a4def89c";g.strokeStyle="#73b5db99";g.lineWidth=1.5;
    const rim=new Path2D("M-23 1Q1 -2 23 4C18 14 0 13 -23 1");
    g.fill(rim);g.stroke(rim);
    ellipse(g,6,5,5,2,white);
    g.rotate(-tilt);
    const fall=(p.time*1.67+(i?.56:0))%1;
    g.translate(6,23+68*fall**2);
    g.globalAlpha*=1-ease(fall,.68,1);
    g.fillStyle="#a4def8a8";
    const drop=new Path2D("M0 -13C-2 -6 -9 0 -7 6C-4 15 9 10 7 2Q6 -3 0 -13Z");
    g.fill(drop);g.stroke(drop);ellipse(g,-2,3,2,3,white);
    g.restore();
  }

  function eye(g,patch,i,p){
    const wink=i?0:p.wink,k=Math.min(1,Math.max(p.close,wink));
    const squeeze=ease(p.frown,.5,.9)*ease(-p.brow,.3,.85)*ease(k,.36,.82);
    const joy=Math.min(1,Math.max(p.smile,wink))*(1-squeeze);
    const cx=i?671:430,cy=i?516:524;
    brow(g,i,p.brow);
    const happy=joy*k;
    if(p.blush>.01||happy>.01){
      g.save();g.translate(i?664:436,(i?591:603)-11*happy);g.scale(78,39);
      const shade=g.createRadialGradient(0,0,0,0,0,1);
      shade.addColorStop(0,"#ffa8b2");shade.addColorStop(.5,"#ffb5bd66");
      shade.addColorStop(1,"#ffb5bd00");
      g.globalAlpha*=.24*ease(Math.max(p.blush,happy),0,.8)+.08*p.blush+.03*happy;
      // Keep the master's darker pink cheek strokes intact.
      g.globalCompositeOperation="darken";
      ellipse(g,0,0,1,1,shade);g.restore();
    }
    const iris=1-ease(k,.68,.76);
    const settle=ease(k,.66,.93);
    const center=cy+18-10*joy-12*squeeze;
    const drawIris=()=>{
      const sy=1-.08*k;
      g.translate(0,cy*(1-sy)+2*k);g.scale(1,sy);
      g.clip(patch.mask);
      g.drawImage(patch.image,patch.x,patch.y);
      gaze(g,patch,i,12*p.gazeX,9*p.gazeY+4*k);
    };
    if(!k){
      g.save();drawIris();g.restore();
    }else{
      // The arch flattens first. Only the lash narrows as the lids meet.
      const arch=Math.max(0,1-k/.43)**2;
      const wide=1-ease(k,.49,.76);
      const top=cy-45;
      const lidY=center-(center-top)*Math.max(0,1-k/.72)**1.85;
      const depth=(cy+65-lidY)*4/3*(1-ease(k,.27,.76));
      const master=iris&&g.getTransform();
      g.save();g.translate(cx,lidY);g.scale((i?1:-1)*(1+.33*wide+.04*arch),1);
      lid(g,settle,joy,squeeze,arch,wide,depth,iris?()=>{
        g.setTransform(master);g.globalAlpha*=iris;drawIris();
      }:null);
      g.restore();
    }
    if(p.tears>.01||squeeze){
      const fold=1-Math.min(1,k/.79)**1.85;
      g.save();g.translate(cx,cy+(center-cy)*(1-fold));g.scale(i?1:-1,1);
      tears(g,p,i,joy,squeeze,fold*iris,settle);
      g.restore();
    }
  }

  function mouth(g,key,p){
    g.save();g.translate(560,616);g.rotate(-.045);
    g.save();g.scale(1,.67);
    const cover=g.createRadialGradient(0,0,34,0,0,49);
    cover.addColorStop(0,tones[key][0]);cover.addColorStop(1,tones[key][0]+"00");
    ellipse(g,0,0,49,49,cover);g.restore();
    g.lineCap="round";g.lineJoin="round";
    g.strokeStyle="#9a4b50";g.lineWidth=3;
    if(p.mouth>.25){
      const sad=p.frown>.5;
      const span=sad?23:29+7*p.mouth;
      const top=sad?-7-14*p.mouth:-5-6*p.mouth;
      const bottom=sad?6+10*p.mouth:8+28*p.mouth;
      const shape=new Path2D();
      if(sad){
        shape.moveTo(-span,5);
        shape.bezierCurveTo(-16,top,16,top,span,5);
        shape.bezierCurveTo(27,bottom+6,12,bottom,0,bottom-2);
        shape.bezierCurveTo(-12,bottom,-27,bottom+6,-span,5);
      }else{
        shape.moveTo(-span,top);
        shape.bezierCurveTo(-17,top+5,17,top+5,span,top);
        shape.bezierCurveTo(span-2,bottom*.68,16,bottom,0,bottom);
        shape.bezierCurveTo(-16,bottom,2-span,bottom*.68,-span,top);
      }
      shape.closePath();
      const coral=g.createLinearGradient(0,top,0,bottom);
      coral.addColorStop(0,"#e57a82");coral.addColorStop(.64,"#ff9ea6");
      coral.addColorStop(1,"#ffc0c4");
      g.fillStyle=coral;g.fill(shape);
      g.save();g.clip(shape);
      ellipse(g,0,bottom,span*.74,(bottom-top)*.36,"#ffc0c499");
      if(!sad&&p.mouth>=.65){
        g.fillStyle="#fff4ed88";
        g.beginPath();g.moveTo(-20,top+4);
        g.quadraticCurveTo(0,top+7,20,top+4);
        g.quadraticCurveTo(0,top+11,-20,top+4);
        g.fill();
      }
      g.restore();g.stroke(shape);
    }else if(p.pout>.04){
      g.stroke(new Path2D("M-24 -3C-22 9 -6 10 0 -2C6 10 22 9 24 -3"));
    }else if(p.frown>.04){
      g.stroke(new Path2D("M-26 4Q0 "+(12-30*p.frown)+" 26 4"));
    }else{
      const corner=-2-4*p.smile;
      g.strokeStyle="#b55d52";g.lineWidth=4.4;
      g.stroke(new Path2D("M-30 "+corner+"C-18 11 17 11 30 "+corner));
    }
    g.restore();
  }

  let composite,lastBase;
  function expression(kit,key,p,eyes,speak){
    if(!eyes&&!speak&&!p.rear)return kit.frontHead;
    if(eyes)separateEyes(kit,key);
    const g=composite??=surface(1086,696);
    const base=eyes?kit.skinFace:kit.frontHead;
    if(lastBase===base&&!p.rear){
      g.clearRect(316,338,470,330);
      g.drawImage(base,316,338,470,330,316,338,470,330);
    }else{
      g.clearRect(0,0,1086,696);
      g.drawImage(base,0,0,1086,696,0,0,1086,696);
    }
    lastBase=p.rear?null:base;
    if(p.rear){
      // Rebuild the small area under the moving clip from the opposite
      // temple. Otherwise the embedded bow would travel with the scalp.
      g.save();
      g.clip(new Path2D("M864 85L824 282L765 338V454L828 499L856 519L885 605V659H1010V85Z"));
      g.clearRect(760,80,256,581);
      g.translate(1086,0);g.scale(-1,1);
      g.drawImage(kit.frontHead,70,80,256,581,70,80,256,581);
      g.restore();
    }
    g.save();g.translate(kit.offset,0);
    if(eyes){
      eye(g,kit.eyes[0],0,p);eye(g,kit.eyes[1],1,p);
      g.drawImage(kit.bangsOverEyes,320,340);
    }
    if(speak)mouth(g,key,p);
    g.restore();
    return g.canvas;
  }

  function project(image,yaw=0,pitch=0){
    if(!yaw&&!pitch){
      c.drawImage(image,120,0,896,696,120,0,896,696);
      return;
    }
    // Each vertical strip is affine between adjacent projected edges.
    // The shear interpolates pitch *within* a strip, including the overlap.
    const depth=x=>1-((x-543)/420)**2;
    const m=c.getTransform();
    const width=32+Math.max(.75,1.8/Math.hypot(m.a,m.b));
    let d=depth(120);
    for(let x=120;x<1016;x+=32){
      const next=depth(x+32),slope=(next-d)/32;
      c.save();
      c.transform(1+78*yaw*slope,22*pitch*slope,0,1,x+78*yaw*d,22*pitch*d);
      c.drawImage(image,x,0,width,696,0,0,width,696);
      c.restore();
      d=next;
    }
  }

  function face(key,p,still){
    layer(()=>{
      const eyes=p.close||p.wink||p.gazeX||p.gazeY||Math.abs(p.brow)>.2||p.tears||p.blush;
      const speak=p.mouth>.04||p.smile>.04||p.pout>.04||p.frown>.04;
      if(still){
        c.drawImage(p.reference,0,0);
        if(!eyes&&!speak)return;
      }
      const kit=getRasterKit(key,p.reference);
      const image=expression(kit,key,p,eyes,speak);
      if(still){
        // Only the opaque interior changes during idle blinking or speech.
        if(image!==kit.frontHead)c.drawImage(image,317,340,464,320,317,340,464,320);
      }else project(image,p.yaw,p.pitch);
    });
  }
  // The near eye and cheek wrap around the same crown as the back view.
  // Draw the profile facing left, keeping the barrette on its own temple.
  function profile(key,p,side,t){
    const kit=getRasterKit(key,p.reference);
    separateEyes(kit,key);
    const ink="#432b3a",silver=grad(160,679,"#fffaf9","#eae6e8","#e2dce3","#b7a7c0");
    c.save();
    if(side>0){c.translate(1086,0);c.scale(-1,1)}
    // As the far cheek disappears, the temple passes in front of the
    // eye. Keep the roots attached to the parting, even at grazing angles.
    c.save();
    const edge=483-192*t;
    c.clip(new Path2D("M0 0H542Q"+edge+" 226 "+edge+" 432V730H0Z"));
    c.translate(59*t,0);
    c.scale(1-.15*t,1);
    path("M249 350Q235 436 223 505Q199 531 218 540C208 644 310 693 439 679L573 424Z",
      grad(410,685,"#efbfae",tones[key][0],"#ffede3",tones[key][1]),ink,6);
    c.save();
    c.translate(-191+88*t,-4);
    c.scale(.82-.22*t,1);
    eye(c,kit.eyes[1],1,{...p,gazeX:-.84});
    c.restore();
    oval(355,590,46,18,"#ff938741");
    line("M330 580l-9 16M352 577l-9 17M373 579l-8 14","#ee877c",5);
    if(p.mouth>.2)path("M245 605Q270 613 294 598Q280 646 245 605","#ed9383","#a44e49",4);
    else line("M246 607Q269 616 287 601","#a44e49",4);
    // Fringe, headband and near lock overlap the roots of the long curls.
    path("M542 87C405 63 245 214 195 412Q181 479 207 515Q211 445 257 408L244 479Q314 447 345 344Q356 416 434 473L523 348",
      silver,ink,6);
    path("M261 254Q365 129 545 198L530 270Q371 194 238 318Z","#584050",ink,5);
    path("M303 218L322 233L310 251L351 230Z","#4eb7ad",null);
    path("M246 345Q296 309 319 326L301 334L315 339Q266 344 241 372Z","#fffcfa",null);
    c.restore();
    c.transform(1,0,-.15*t,1,-105*t,0);
    path("M"+(542+118*t)+" 87Q396 163 409 392C418 518 503 608 380 704Q452 704 501 649Q482 722 427 763C587 734 619 580 586 410",
      silver,ink,6);
    line("M480 251Q420 416 507 529Q542 615 471 667","#b8a7bd",5);
    path("M432 339Q464 389 545 360L512 381L525 389Q469 405 432 339","#fffafa",null);
    c.restore();
  }

  function backHair(side,t){
    const plum="#432b3a",wash="#a28ca6";
    const fill=grad(92,1088,"#eee8ea","#eae4e6","#ded4e2","#c6b6cd","#b9a9c3","#c9eee5");
    c.save();
    if(t<1){
      const edge=480-384*t;
      if(side>0){c.translate(1086,0);c.scale(-1,1)}
      c.clip(new Path2D("M0 0H1086V1160H"+(edge-64)+"Q"+(edge+100)+" 908 "+edge+" 525H0Z"));
      if(side>0){c.translate(1086,0);c.scale(-1,1)}
    }
    path("M542 87C478 28 300 137 239 354C210 471 282 627 199 692Q246 699 284 650C256 751 134 753 151 893Q172 1004 258 1017Q195 984 223 914Q312 864 303 799C336 912 249 974 254 1046Q358 1102 455 1008Q421 1071 377 1075C495 1101 536 1004 544 940C564 1061 678 1087 723 1056Q689 1048 680 983C740 1077 847 1037 857 989C801 1011 816 946 854 906C928 806 783 750 787 618Q818 663 881 617C844 605 858 529 855 433C844 264 638 4 542 87Z",fill,plum,7);
    path("M267 497Q244 665 239 671Q356 626 322 367Q300 691 225 760C168 823 166 885 205 923Q183 840 283 775Q382 707 373 530Q414 753 318 875C286 919 274 983 292 1016Q291 952 397 877Q459 820 463 650C467 826 456 869 412 962Q529 894 524 708Q591 1003 693 1056Q610 920 639 822Q696 949 784 971C722 883 763 839 685 730C766 804 779 791 818 878Q905 830 779 714Q692 601 718 361Q732 570 808 596Q758 462 766 345Q650 121 545 131Q361 111 267 497",grad(175,1000,"#e9e1e4","#e4dce5","#cbb8ce","#a698b1","#a3bcbe"),null);
    path("M273 344C331 193 471 66 531 134C467 70 357 222 338 289L336 265L315 318L303 300Z M551 135Q613 67 752 275L722 253L727 275Q691 219 665 216L666 207Q603 109 551 135 M335 367Q384 410 451 349L434 371L462 361Q417 428 379 407L367 416Z M479 353Q544 395 613 348L591 381L602 381Q555 427 504 392L499 399Z M656 355Q706 395 747 390L731 406Q691 416 656 355","#fffafbf0",null);
    line("M239 463Q239 263 414 132M273 560C353 699 148 764 167 858M334 808C426 735 391 550 424 401M329 997C513 827 421 716 473 528M576 353C537 657 614 706 641 936M677 441C645 818 811 729 810 909M615 159Q748 227 803 431",wash,4);
    line("M272 513Q303 557 296 652M416 870Q348 939 337 970M557 895Q583 1010 653 1038M725 776Q792 866 772 922","#fff9",5);
    c.restore();
  }

  function rear(key,p){
    const u=p.rear, side=p.turn>0?1:-1;
    const t=ease(u,.29,.74);
    if(u<.29)face(key,{...p,yaw:p.yaw+side*1.22*ease(u,0,.29)},false);
    layer(()=>{
      if(u>=.29){
        backHair(side,t);
        if(t<1)profile(key,p,side,t);
      }
      // The right temple travels behind the skull on a right turn.
      // On a left turn the clip stays on the hair behind the cheek.
      const visible=side<0 ? 1 : 1-ease(u,0,.27)+ease(u,.75,1);
      if(!visible)return;
      const profileAngle=Math.sin(Math.PI*u);
      const x=side<0 ? 858-630*ease(u,.12,.98) : u<.5 ? 858-50*profileAngle : 228+50*profileAngle;
      const facing=side<0 ? (x-543)/315 : u<.5 ? 1 : -1;
      c.save();
      c.translate(x,-42*profileAngle);
      c.globalAlpha*=visible;
      c.scale((facing<0?-1:1)*(.78+.22*Math.abs(facing)),1);
      c.translate(-858,0);
      ribbons.over(key,p);
      c.restore();
    });
  }
  return {hair,face,rear};
};
