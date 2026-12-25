"use strict";

// Tool coordinates and wrist targets share the same local frame. The free hand
// can move independently without the other hand slipping off its handle.
(() => {
  const {sin, cos, PI} = Math;
  const propScale=name=>name==="write"||name==="draw" ? .87 : 1;
  function ease(t) {
    const u = Math.max(0, Math.min(1, t));
    return u*u*(3-2*u);
  }
  function keyboard(t) {
    // Alternate between the two rows, lifting clear before changing keys.
    const taps=[[2,0],[3,1],[2,1],[1,0],[0,1],[1,1],[2,0],[3,0]];
    const phase=t%2.44;
    const beat=Math.min(phase/.25,taps.length),i=Math.floor(beat)%taps.length;
    const slide=ease((beat%1-.47)/.46);
    const [col,row]=taps[i],next=taps[(i+1)%taps.length];
    const strike=ease((beat%1)/.23)-ease((beat%1-.29)/.26);
    const rowY=row+(next[1]-row)*slide;
    return {x:19+11*(col+(next[0]-col)*slide)+rowY*4,
      y:11+rowY*8+strike*1.5,col,row,strike};
  }
  function gamePad(t){
    const beat=t*4,press=sin(PI*(beat%1))**2;
    const a=PI*.5*(Math.floor(beat)+ease((beat%1-.67)/.33));
    return {dx:cos(a),dy:sin(a),press,button:Math.floor(beat)%4};
  }
  function bite(t) {
    const phase = t % 2.85;
    const lift = ease((phase-.68)/.87) - ease((phase-1.72)/1.05);
    // Leave the plate sideways and clear the bow before turning in to the lips.
    const arc = sin(PI*lift);
    const chew = ease((phase-1.76)/.12)-ease((phase-2.19)/.18);
    return {
      x:19+lift+49*arc, y:-9-57*ease((lift-.16)/.68),
      angle:.14-.21*lift+.06*arc,
      piece:ease((phase-.56)/.12)-ease((phase-1.55)/.16),
      mouth:ease((phase-1.21)/.27)-ease((phase-1.61)/.16)+.19*chew*sin(PI*(phase-1.76)/.29)**2
    };
  }
  function turn(t) {
    const phase=t%2.74;
    const fold=ease((phase-1.21)/.93);
    const arc=sin(PI*fold),span=1-2*fold;
    // The reader turns the page with the thumb on the inside. The
    // visible fingers slide up the outside edge and then settle back.
    const pinch=ease((phase-.75)/.5)*(1-ease((phase-1.36)/.86));
    const handY=12-30*pinch;
    return {arc,span,fold,handY,handX:61-4*(handY+28)/61};
  }
  // One continuous pen path drives both the visible ink and the wrist.
  // Consecutive strokes are separated by a short lift across the paper.
  const drawing=[
    [.51,2.77,[[-24,-3],[-23,-19],[-12,-12],[-4,-13],[4,-12],[15,-19],[15,-4],[19,3],[15,12],[5,16],[-12,16],[-23,11],[-26,4],[-24,-3]]],
    [3.06,3.27,[[-13,1],[-13,4]]],
    [3.51,3.72,[[4,1],[4,4]]],
    [3.89,4.4,[[-9,7],[-6,9],[-4,7],[-1,9],[1,7]]],
    [4.68,5.62,[[29,3],[21,-4],[22,-9],[25,-10],[29,-7],[33,-10],[36,-7],[35,-3],[29,3]]]
  ];
  function trace(points,u){
    const t=Math.min(1,Math.max(0,u))*(points.length-1);
    const i=Math.min(points.length-2,Math.floor(t)),f=t-i;
    const a=points[i-1]||points[i],b=points[i],c=points[i+1],d=points[i+2]||c;
    return b.map((v,j)=>v+(c[j]-v)*f*f*(3-2*f)+.5*f*(1-f)*((1-f)*(c[j]-a[j])-f*(d[j]-v)));
  }
  function pen(t,draw) {
    if(draw){
      let x=-12,y=9,prev=0;
      for(const [start,end,points] of drawing){
        if(t<start){
          const u=ease((t-prev)/(start-prev));
          x+=(points[0][0]-x)*u;
          y+=(points[0][1]-y)*u-5*sin(PI*u);
          break;
        }
        [x,y]=trace(points,(t-start)/(end-start));
        if(t<=end)break;
        prev=end;
      }
      const lift=ease((t-5.62)/.32);
      return {x:x+6*lift,y:y-9*lift,angle:1.14-.017*y+.05*sin(3*t)};
    }
    const phase=t%2.26;
    const u=ease((phase-.23)/1.58),back=t<4.52?ease((phase-1.81)/.45):0;
    const row=10*(Math.min(2,Math.floor(t/2.26))+back)-7;
    return {x:-27+50*(u-back),y:row+3*sin(16*PI*u)-7*sin(PI*back),angle:1.16-.012*row+.06*cos(16*PI*u)};
  }
  function parcel(t) {
    return ease((t-1.6)/.66)-ease((t-3.92)/.72);
  }

  window.chibiPropPose = function (name,t) {
    const sway=sin(2.4*t);
    function pose(bodyYaw,x,y,a,left,right) {
      // Move the tool and both contacts together toward the working side.
      x+=16*bodyYaw;
      const scale=propScale(name);
      const hand=([u,v,shape="grip",r=0])=>[
        x+scale*(u*cos(a)-v*sin(a)), y+scale*(u*sin(a)+v*cos(a)), shape, r+a
      ];
      return {prop:name, bodyYaw, propX:x, propY:y, propAngle:a, leftArm:hand(left), rightArm:hand(right)};
    }
    switch(name) {
      case "code": {
        const key=keyboard(t);
        const r=.46-.16*key.strike;
        return pose(-.52,-13,62+sway,.013*sway,[-39,30,"wrap",.12],
          [key.x+6*cos(r)+14*sin(r),key.y+3+6*sin(r)-14*cos(r)-7*(1-key.strike),"type",r]);
      }
      case "game":{
        const pad=gamePad(t);
        // The body turns left while the controller remains close to the
        // screen-facing shoulder. Keep both hands on the grips.
        return pose(-.60,4*sin(4*t),61+2*sway,.09*sin(t*5.3),
          [-49+cos(5*t),8+2*sin(7*t),"wrap",1.28],
          [49+1.5*pad.dx,7+3*pad.dy-3*pad.press,"wrap",-1.28+.11*pad.dx]);
      }
      case "search": {
        const up=ease((t-.28)/.89)-ease((t-4.82)/.84);
        const scan=sin(3.1*t);
        const x=-37+5*scan, y=5-31*up+2*sway;
        const a=.61+.12*scan;
        const result=pose(-.44,x,y,a,[0,59,"grip",-.2],[0,0]);
        result.rightArm=[48,66,"relax",-.25];
        return result;
      }
      case "fix": {
        const phase=t%1.42;
        const angle=.12-1.03*(ease((phase-.15)/.47)-ease((phase-.8)/.52));
        const result=pose(.42,6,38,angle,[0,0],[0,49,"grip",.18-.51*angle]);
        result.leftArm=[result.propX-41,result.propY+23,"hold",.34];
        return result;
      }
      case "phone": {
        const slide=t%1;
        const flick=ease(slide/.27)-ease((slide-.38)/.42);
        return pose(-.44,-5,56+1.5*sway,-.12+.03*sway+.07*flick,[-22,20,"wrap",1.49],
          [22+sin(PI*flick),20-16*flick,"wrap",-1.48-.12*flick]);
      }
      case "cake": {
        const fork=bite(t);
        const result=pose(-.36,-26,60,0,[-25,20,"hold",.43],
          [fork.x+58*cos(fork.angle),fork.y+58*sin(fork.angle),"grip",.32+fork.angle]);
        result.mouth=fork.mouth;
        return result;
      }
      case "book": {
        const page=turn(t);
        return pose(-.38,3,59+2*sway,.04*sway,[-58,12,"wrap",1.48],
          [page.handX,page.handY,"wrap",-1.48]);
      }
      case "write": case "draw": {
        const nib=pen(t,name==="draw");
        const row=name==="write"?ease((t-4.07)/.45):0;
        // Bring the pad under the supporting hand and reach the far
        // side with the pencil, keeping the writing wrist out to the right.
        const grip=20+23*ease((32-nib.x)/54);
        const result=pose(-.42,-6+1.7*sway+4*row,77+sway-4*row,.069+.022*cos(2.4*t),[-56,10,"wrap",1.42],
          [nib.x+grip*sin(nib.angle),nib.y-grip*cos(nib.angle),"grip",nib.angle-.53]);
        result.nib=nib.x/40;
        return result;
      }
      case "pillow": case "sleep": {
        const asleep=name==="sleep";
        const cuddle=asleep ? 1 : .5-.5*cos(t*2.1);
        const grip=54-2*cuddle;
        return pose(-.36,asleep ? -5 : -4, asleep ? 57+1.5*sin(1.7*t) : 61-8*cuddle,
          asleep ? -.2 : -.08+.1*sway,[-grip,12,"wrap",1.05],[grip,asleep?14:12,"wrap",-1.05]);
      }
      case "download": {
        const open=parcel(t);
        return pose(-.36,0,62+3*sway,.025*sway,[-51,10,"wrap",1.49],
          [51,10-26*open,"wrap",-1.49+.21*open]);
      }
    }
  };

  window.createChibiProps = function ({c,ink,fine,white,gold,path,line,oval,box,grad,at,pair,spark,heart}) {
    const mint="#90e3ce", teal="#347b81", cream="#fff2c8", rose="#f77f95";
    function bunny(x,y,s) {
      at(x,y,0,()=>{
        oval(-3,-6,2,5,white,null,0,-.42);
        oval(3,-6,2,5,white,null,0,.42);
        oval(0,1,7,6,white);
      },s);
    }
    function laptop(t) {
      const key=keyboard(t);
      path("M-47 11L50 6Q55 6 56 9L67 24V29Q66 32 61 32H-45Z",grad(7,33,"#fcfaff","#cfccdf","#8a8ca9"),ink,2.5);
      line("M9 25L66 25M15 29H27",fine,1.7);
      for(let row=0;row<2;row++)for(let col=0;col<4;col++){
        const press=key.row===row&&key.col===col?key.strike:0;
        const x=19+col*11+row*4,y=11+row*8+1.5*press;
        box(x-4.5,y-2.7,9,5.5,1.7,press>.4?mint:"#717899","#444465",1.15);
        line("M"+(x-2.4)+" "+(y-1)+"h4","#e9edfc",1);
      }
      path("M-69 -36Q-75 -36 -73 -29L-57 26Q-56 31 -50 31H13Q18 31 16 25L0 -31Q-1 -36 -7 -36Z",
        grad(-36,31,"#e9e7f2","#b9b7c6","#9797ab"),ink,2.7);
      path("M-70 -33H-13L-56 19Z","#ffffff23",null);
      line("M-69 -33H-6L1 -14","#fff9",2.3);
      at(-29,-2,-.24,()=>bunny(0,0,1.14));
      oval(60,29,2,1.25,key.strike>.5 ? mint : white);
    }
    function controller(t) {
      const pad=gamePad(t);
      path("M-36 -22Q-23 -28 -14 -20H14Q24 -28 36 -22C53 -15 61 32 45 34Q36 36 25 16Q0 10 -25 16C-39 42 -57 41 -53 12Q-50 -16 -36 -22Z",
        grad(-24,35,"#fffdfa","#e2dfef","#a5b2cf"),ink,2.9);
      path("M-33 -14H-25V-7H-18V1H-25V8H-33V1H-40V-7H-33Z","#465171",ink,1.7);
      [rose,gold,mint,"#b5a8ed"].forEach((color,i)=>{
        const x=30+9*cos(i*PI/2), y=-3+9*sin(i*PI/2);
        oval(x,y,4,4,color,ink,1.6);
        if(pad.button===i)oval(x-1,y-1,2*pad.press,2*pad.press,white);
      });
      box(-9,-13,18,5,2,teal,ink,1.2);
      pair(()=>{oval(13,6,7,7,"#384158",ink,1.4);oval(13+2*sin(t*4),5,5,5,"#7a829d")});
    }
    function lens(t) {
      box(-7,28,14,49,6,grad(28,79,teal,"#293757"),ink,3);
      box(-9,31,18,10,3,gold);
      oval(0,0,32,32,"#65d5da35",ink,9);
      oval(0,0,32,32,null,grad(-37,32,cream,gold,"#cb8355"),5);
      path("M-28 2Q-28 -26 -3 -28L-24 15Q-28 11 -28 2M-18 21L6 -28 12 -26 -13 24Z","#ffffff8f",null);
      spark(15,8,7+3*sin(4*t),white);
    }
    function wrench(t,angle) {
      // The housing stays in the left hand as the ratchet pivots about its bolt.
      at(0,0,-angle,()=>{
        box(-46,-14,58,43,6,grad(-14,29,"#e9edf0","#9eacc5"),ink,2.4);
        box(-40,-8,21,13,3,teal,ink,1.6);
        line("M-36 -2H-26",mint,2.5);
        line("M-22 10V19M-17 10V19",fine,2);
      });
      path("M-8 14C-27 5 -22 -17 -10 -20L-8 -3 0 2 8 -3 10 -20C22 -17 27 5 8 14L10 69Q10 81 0 81Q-10 81 -10 69Z",
        grad(-20,82,"#f8ffff","#a0b7cb","#7188a6"),ink,2.9);
      line("M-14 -12Q-19 2 -5 11L-5 28","#ffffffe0",3);
      path("M-10 -7L0 -13 10 -7 10 5 0 11 -10 5Z",gold,ink,1.8);
      oval(0,-1,5,5,"#976744",ink,1.4);
      box(-10,27,20,49,6,grad(28,75,mint,teal));
      oval(0,70,4,4,white,ink,1.5);
    }
    function phone() {
      box(-22,-34,44,74,8,"#62677b",ink,2.6);
      box(-22,-37,43,73,8,grad(-37,36,"#cbf5e8","#7ec9c3"),ink,2.6);
      box(-18,-33,16,20,5,"#e2fcf4",teal,1.4);
      for(const y of [-28,-18]){oval(-12,y,4,4,"#45405e",ink,1);oval(-13,y-1,1.5,1.5,"#abfff7")}
      oval(-6,-23,1.8,2,cream);
      bunny(0,7,1.22);
      spark(11,-6,5,white);
      heart(1,13,3.4,rose);
    }
    function cake(t) {
      // The fork carries a separate morsel to the mouth and returns empty.
      path("M-47 11Q-46 26 -16 27L17 27Q35 26 41 11Z","#c3d8e4",ink,2.4);
      oval(-3,11,44,8,"#faf6fb",ink,2.4);
      path("M-36 9L-30 -16Q-26 -31 -7 -32Q14 -32 21 -15L26 6Q13 17 -36 9Z",
        grad(-30,14,"#c58654","#83443e","#683833"),ink);
      oval(-9,-7,23,21,"#dc9967",ink,2);
      line("M-16 7C-37 -7 -12 -37 4 -16Q17 -2 0 6C-12 11 -25 -4 -12 -12Q-4 -17 -3 -7","#fff3cc",6);
      path("M-28 -21Q-15 -40 8 -30Q20 -26 16 -19Q12 -16 7 -20Q1 -14 -5 -19Q-15 -23 -18 -18Q-29 -15 -28 -21",white,ink,1.5);
      oval(-6,-30,7,7,"#dd475a",ink,1.8);
      oval(-8,-32,2.5,2,white);
      path("M1 -32Q6 -45 17 -39Q12 -30 1 -32","#6dc499",ink,1.5);
      const {x,y,angle,piece}=bite(t);
      at(x,y,angle,()=>{
        path("M-6 -7H8Q14 -7 15 -2L57 -4Q64 0 57 4L15 2Q14 7 8 7H-6L-5 4H6V1H-6V-1H6V-4H-6Z","#dfecf6",ink,1.7);
        if(piece>0)at(-1,0,0,()=>{
          c.globalAlpha*=piece;
          box(-10,-8,19,16,5,"#cb8557",ink,1.8);
          line("M-7 -4Q-3 1 6 -3",cream,4);
        });
      });
    }
    function book(t) {
      const {arc,span,fold}=turn(t);
      path("M7 28L8 48 13 44 19 47 17 26Z","#e76671",ink,1.4);
      pair(()=>{
        path("M0 -27Q28 -42 57 -33L55 29Q36 22 0 35Z",grad(-32,34,"#fff7e2","#e8cdc3"),ink);
        line("M4 -24Q31 -35 54 -30","#b38a7e",1.4);
      });
      // The page bows across the spine. Keep the two edges ordered so
      // the curl has a rounded silhouette even when seen end-on.
      if(fold>0&&fold<1){
        const mid=26*span,half=26-12*arc;
        const left=mid-half,right=mid+half;
        const top=-28-14*arc;
        c.beginPath();c.moveTo(0,-19);
        c.lineTo(left,-28);
        c.bezierCurveTo(left,top+4,mid-6,top-2,mid,top-2);
        c.bezierCurveTo(mid+8,top-2,right,top-2,right,-28);
        c.closePath();
        c.fillStyle=grad(-45,-20,"#fffced","#fff1d9","#dbb8ac");c.fill();
        c.strokeStyle="#ac7a66";c.lineWidth=1.6;c.stroke();
        c.beginPath();c.moveTo(left+3,-27);
        c.bezierCurveTo(left+3,top+1,right-3,top+1,right-3,-27);
        c.strokeStyle="#c6a188";c.lineWidth=1.25;c.stroke();
      }
      pair(()=>{
        path("M0 -20Q23 -34 61 -28L57 33Q24 26 0 39Z",grad(-29,38,"#579799","#316979","#305067"),ink,2.7);
        line("M5 -17Q27 -29 56 -24L53 27Q29 23 5 34Z","#e8c688",1.8);
        line("M44 -25Q46 -15 56 -14M41 26Q42 15 53 15","#e8c688",1.6);
        spark(31,1,11,gold);
        spark(22,12,4,cream);
      });
    }
    function sketch(t,draw) {
      path("M-55 -27Q-54 -32 -49 -32H50Q55 -31 55 -26L58 31Q59 40 51 40H-50Q-58 40 -58 32Z",grad(-32,39,"#d58e62","#ac5c52"),ink,2.2);
      box(-53,-28,106,64,4,"#ffe3b5","#835155",1.5);
      box(-52,-30,104,63,4,grad(-30,32,"#fff7e4","#fffdf9"),"#af7d71",1.2);
      for(let i=-4;i<=4;i++){
        oval(i*11,-25,2,2,"#a87464");
        box(i*11-1.5,-35,3,11,1.5,"#ffda83","#704047",1.3);
      }
      if(draw){
        const colors=["#b55d48","#562b39","#562b39","#783544","#e06180"];
        drawing.forEach(([start,end,points],i)=>{
          if(t<=start)return;
          const q=Math.min(1,(t-start)/(end-start));
          const line=new Path2D();
          line.moveTo(...points[0]);
          for(let j=1;j<q*96;j++)line.lineTo(...trace(points,j/96));
          line.lineTo(...trace(points,q));
          if(q===1 && (i===0 || i===4)){
            c.save();c.globalAlpha*=ease((t-end)/.25);
            c.fillStyle=i===0?"#ffdfb1":"#ffafc5";c.fill(line);c.restore();
          }
          c.strokeStyle=colors[i];c.lineWidth=i===1||i===2?3.1:1.9;c.stroke(line);
        });
      }else{
        for(let y=-14;y<=24;y+=10)line("M-35 "+y+"H35","#cfcedf",1.4);
        line("M-29 -18H-12M-6 -18H19",teal,2.4);
        heart(26,19,5,rose);
        for(let i=0;i<3;i++)at(0,-7+i*10,0,()=>{
          const progress=ease((t-i*2.26-.23)/1.58);
          c.beginPath();c.rect(-32,-7,5+50*progress,14);c.clip();
          line("M-27 0q3 -6 6 0t6 0t6 0t6 0t6 0t6 0t6 0t6 0",ink,2.3);
        });
      }
    }
    function pencil(t,draw){
      const nib=pen(t,draw);
      at(nib.x,nib.y,nib.angle,()=>{
        box(-3.5,-59,7,49,3,draw ? "#ef8d57" : "#4999ab",ink,2);
        if(draw) {
          path("M-3.5 -12L0 0L3.5 -12Z","#f7d6af",ink,1.3);
          path("M-1 -4L0 0L1 -4Z",ink,ink,1);
          box(-3.5,-60,7,7,2,"#ed718d",ink,1.4);
          line("M-3 -51H3",gold,3);
          line("M-1 -49V-28","#fff9",1.4);
        } else {
          path("M-4 -14L0 0 4 -14Z",cream,ink,1.6);
          box(-4,-60,8,7,1.4,rose,ink,1.4);
          line("M-4 -52H4",gold,2.8);
        }
      });
    }
    function cushion() {
      path("M-16 -41Q0 -76 16 -41L25 -26L51 -22Q75 -18 56 4L38 20L42 43Q47 73 19 58L0 47L-20 58Q-47 73 -42 43L-38 20L-56 4Q-75 -18 -51 -22L-25 -26Z",
        grad(-57,62,"#fff6ac","#ffe587","#ffcf5f","#eba454"),ink,3.1);
      path("M-56 0Q-74 -22 -25 -22L-4 -51Q8 -58 15 -38L24 -23Q2 -48 -7 -32L-16 -20Q-21 -14 -34 -14Q-51 -12 -56 0","#fff5c1",null);
      line("M-11 -39Q-2 -58 7 -48M-52 -13L-36 -16","#fffcec",4.3);
      line("M-38 42Q-42 65 -21 52L-1 41Q5 43 20 51Q43 65 37 41","#edaa40",2.2);
      path("M32 7L39 5L35 9L42 10L33 11","#eaa13d",null);
    }
    function packageArt(t) {
      const open=parcel(t);
      path("M-50 -28L-31 -44H31L50 -28Z","#f9d4a6",ink);
      if(open>0) {
        at(0,-27,0,()=>{
          path("M-48 0L-33 -28H33L48 0Z","#edba85",ink);
          oval(0,-3,47,9,"#754440");
          at(0,-20,0,()=>{spark(0,0,17,gold);spark(-25,-7,8,cream);spark(25,-10,10,cream)});
        },1,open);
      }
      box(-51,-28,102,65,4,grad(-29,36,"#fad39f","#dea071"),ink,2.7);
      box(-10,-27,20,63,1,"#ffebbc","#c58d69",1.5);
      box(-42,-15,25,19,2,white,"#bb8667",1.4);
      line("M-38 -9H-22M-38 -4H-28",fine,1.8);
      box(15,5,22,23,5,teal,ink,1.5);
      line("M26 10V21M20 16L26 22L32 16",white,3);
      if(open>0)pair(()=>at(50,-28,0,()=>{
        path("M0 0L-12 -9L13 -12L25 8L0 15Z","#f6c186",ink,2);
      },open));
    }
    const props={code:laptop,game:controller,search:lens,fix:wrench,phone,cake,book,
      write:t=>sketch(t,false),draw:t=>sketch(t,true),sleep:cushion,pillow:cushion,download:packageArt};
    return function drawProp(p,held=false) {
      const render=held?t=>pencil(t,p.prop==="draw"):props[p.prop];
      if(!render)return;
      const weight=p.weight??1;
      if(weight<=.22)return;
      let x=p.propX,y=p.propY;
      if(weight<.62){
        // Follow the support wrist through the last part of the reach.
        const target=window.chibiPropPose(p.prop,p.t);
        const lock=1-ease((weight-.22)/.4);
        x+=lock*(p.leftArm[0]-target.leftArm[0]+target.propX-x);
        y+=lock*(p.leftArm[1]-target.leftArm[1]+target.propY-y);
      }
      at(x,y,p.propAngle,()=>{
        c.globalAlpha*=ease((weight-.22)/.34);
        render(p.t,p.propAngle);
      },propScale(p.prop));
    };
  };
})();
