"use strict";

window.CHIBI_RATE = .75;
window.createChibiPerformance = (()=>{
  const {sin,cos,PI,max,min,abs}=Math;
  const clamp=x=>max(0,min(1,x));
  const ease=x=>clamp(x)**2*(3-2*clamp(x));
  // Seconds at the desktop's default speed. A zero duration holds until released.
  const lengths={
    idle:0, thinking:0, sunglasses:0, sit:0, sleep:0, lift:0, perch:0, peek:0, lean:0,
    walkLeft:0,walkRight:0,runLeft:0,runRight:0,walkFront:0,walkBack:0,runFront:0,runBack:0,
    shy:4.96,surprise:4.28,startled:4.275,download:5.875,draw:6.355,hear:5.49,talk:5.2,
    expect:2.13,proud:2.67,confused:2.88,nervous:2.56,down:4.05,touched:4.14,love:3.42,serious:2.85,
    code:5.72,game:5.635,search:6.105,fix:5.82,phone:5.875,cake:5.73,book:6.35,write:6.79,pillow:8.09,
    pet:3.57,poke:1.4,wave:3.82,cling:4.805,daydream:6.95,doze:7.54,stretch:5.49,yawn:4.92,hair:5.75,
    happy:6.835,cat:6.56,ignite:6.89,cute:6.05,smile:6.235,watch:6.79,sad:6.2,cry:7.295,
    sweat:6.32,angry:6.1,disdain:6.4,blank:6.15,
  };
  window.CHIBI_ACTIONS=Object.keys(lengths).filter(k=>k!=="idle");
  window.chibiDuration=name=>lengths[name];
  const props=new Set("code game search fix phone cake book write draw pillow sleep download".split(" "));
  // Translate the tool and its contacts together to keep the shorter
  // supporting arm in reach without rocking the tool on each keystroke.
  const gripOffsets={
    code:[3,-7],write:[3,-6],draw:[3,-6],search:[6,0],
    game:[0,8],phone:[-1,4],cake:[7,-2],book:[0,2],
    pillow:[3,3],sleep:[1,-1],download:[4,3]
  };
  const locomotion=new Set("sit sleep perch lean peek lift happy stretch".split(" "));
  const stride=/^(walk|run)/;
  function neutral(time){
    const breath=sin(time*1.95);
    return {motion:0,follow:1,yaw:0,pitch:0,bodyYaw:0,x:0,y:0,roll:0,tilt:.012*sin(time*1.4),headX:0,headY:breath*1.45,turn:0,back:false,rear:0,
      hair:.014*sin(2.1*time),wind:0,flare:breath,sit:0,seat:0,ledge:0,peek:0,stance:1,
      leftLeg:[-19,143,-20,189,0],rightLeg:[19,143,20,189,0],
      leftArm:[-56,84,"relax",.32],rightArm:[56,84,"relax",-.32],
      close:0,smile:0,mouth:0,wink:0,blush:0,brow:0,gazeX:0,gazeY:0,tears:0,pout:0,frown:0,
      glasses:0,cat:0,sweat:0,hearts:0,glow:0,idea:0,prop:null,propX:0,propY:75,propAngle:0,weight:0,nib:0};
  }
  function gesture(p,name,t,heading){
    p.motion=Number(name!=="idle");
    if(p.motion)p.follow=props.has(name)||stride.test(name)?0:.14;
    const w=sin(t*3.6), b=cos(t*2.3), pulse=.5-.5*cos(PI*t);
    const left=(x,y,style="fist",r=0)=>p.leftArm=[x,y,style,r];
    const right=(x,y,style="fist",r=0)=>p.rightArm=[x,y,style,r];
    const smile=(amount=1)=>{p.smile=1;p.close=amount;p.mouth=.52*amount};
    const tilt=a=>{p.tilt=a;p.headX=33*a};
    const nod=amount=>{p.headY+=amount};
    const folded=()=>{left(-24,68,"relax",-.75);right(24,66,"grip",.72)};
    const heart=rise=>{left(-24,54-rise,"grip",.48);right(24,54-rise,"grip",-.48)};
    const surprise=()=>{p.mouth=.6+.16*w;p.idea=.92;p.brow=-.55;nod(-4)};
    if(stride.test(name)||locomotion.has(name)){
      p.stance=0;
      window.chibiLocomotion(name,t,p,heading);
    }
    if(props.has(name)){
      Object.assign(p,window.chibiPropPose(name,t));p.weight=1;
      if(name!=="sleep"){
        nod(2+1.5*w);tilt(-.045+.024*b);
      }
      if(gripOffsets[name]){
        const [dx,dy]=gripOffsets[name];
        p.propX+=dx;p.propY+=dy;
        const grips=name==="search"?[p.leftArm]:[p.leftArm,p.rightArm];
        for(const hand of grips){
          hand[0]+=dx;hand[1]+=dy;
        }
        if(name==="cake"){
          p.headX+=dx;p.headY+=dy;
          // Grip farther down the fork handle as it arcs around the bow.
          const hand=p.rightArm,angle=hand[3]-.32;
          const slide=14*ease((hand[0]-65)/34);
          hand[0]-=slide*cos(angle);hand[1]-=slide*sin(angle);
        }
      }
    }
    switch(name){
      case "draw":case "write":
        nod(3+1.7*sin(t*4.1));tilt(-.055+.045*p.nib);p.headX-=2;break;
      case "code":nod(1.6*sin(9*t));break;
      case "game":
        tilt(-.042+.05*sin(t*4));p.roll+=.023*sin(4*t-.55);
        p.brow=.6;p.mouth=.4*pulse;break;
      case "pillow":smile(.95*(.5-.5*cos(2.1*t)));p.mouth=0;tilt(-.12);p.blush=.42;break;
      case "lean":folded();break;
      case "download":p.glow=ease((t-1.75)/.65)*ease((4.6-t)/.8);nod(5*p.glow);break;
      case "peek":
        // Keep the dock's grip and breathing motion as the wrist approaches the chin.
        p.leftArm[0]-=8;p.leftArm[1]-=25;break;
      case "wave":{
        const phase=7.6*t-.52*sin(2.8*t),beat=sin(phase);
        left(-57+3.5*beat,-12+3*beat**2+2*cos(phase),"open",-.12+.36*sin(phase-.45));
        right(49,81+1.5*w,"relax",-.32);
        tilt(.085+.058*sin(3.6*t-.6));
        p.mouth=.63+.2*b;p.wink=ease((.26-abs(t-2))/.15);p.hair+=.04*w;break;
      }
      case "pet":
        smile(ease(t*2));p.mouth=.12;p.blush=.44;tilt(-.09+.075*w);
        nod(6+3*cos(7*t));left(-44,78,"relax",.32);right(44,78,"relax",-.32);
        p.hair+=.06*w;break;
      case "poke":
        p.wink=1;p.smile=.82;p.pout=1;p.blush=.72;
        tilt(.16+.08*sin(13*t)*Math.exp(-2*t));p.headX+=6;break;
      case "cling":
        tilt(.09+.065*b);
        left(-57+3*w,38+6*b,"open",-.38+.1*w);
        right(56-3*sin(3.6*t-.5),42+6*sin(2.3*t+.8),"open",.4+.1*b);
        p.blush=.5;p.hearts=pulse;p.mouth=.52*abs(w);nod(4*b);break;
      case "hair":{
        const comb=(1-cos(t*3.4))*.5;
        right(53+5*comb+3*sin(PI*comb),-14+80*comb,"comb",.24+1.05*comb);
        p.hair+=.085*sin(t*3.4-.6);tilt(-.115+.038*comb);break;
      }
      case "daydream":tilt(.095*sin(t));p.mouth=.17;p.close=.23;break;
      case "doze":{
        const drop=ease((t%3.5)/2)*ease((3.2-t%3.5)/.34);
        nod(16*drop);p.close=drop;tilt(.05+.13*drop);p.mouth=.23*drop;
        p.idea=ease((t%3.5-2.83)/.36);break;
      }
      case "yawn":
        p.close=.96;p.mouth=.94*sin(PI*t/lengths.yawn);
        right(48,82,"relax",-.32);
        nod(-7*p.mouth);tilt(-.07);p.tears=.62;break;
      case "hear":
        right(59,-9+2*w,"open",.28);tilt(-.06+.025*w);nod(-2+2*sin(6*t));break;
      case "talk":
        p.mouth=.25+.6*abs(sin(9*t));left(-54,52+8*w,"open",-.55+.2*b);
        tilt(-.07+.045*w);right(48,82,"relax",-.32);break;
      case "thinking":
        left(-42,76,"relax",.32);tilt(.11+.035*b);
        p.brow=.42;p.pout=.8;break;
      case "watch":
        tilt(-.09+.03*b);left(-26,68,"grip",.45);right(26,68,"grip",-.45);
        p.glow=.45*pulse;break;
      case "shy":{
        left(-34,44,"grip",.36);right(34,46,"grip",-.36);
        p.blush=.72;nod(7+1.5*b);tilt(.065+.033*w);
        p.close=.8*ease((.45-abs(t-2.5))/.3);break;
      }
      case "surprise":surprise();left(-51,-9+2*b,"open",-.38);right(56,54+4*w,"open",.55);break;
      case "startled":
        surprise();left(-57+3*w,-9+3*b,"open",-.46);right(57-3*b,-5+4*w,"open",.43);
        p.y=-21*abs(sin(7*t))*Math.exp(-t);p.sweat=.8;tilt(.07*sin(13*t));break;
      case "expect":
        left(-42,34+1.5*w,"fist",.35);right(42,34+1.5*w,"fist",-.35);tilt(.08+.03*b);
        p.glow=1;p.mouth=.5;nod(w*3);break;
      case "proud":
        left(-41,76,"fist",.32);right(41,76,"fist",-.32);nod(-4);tilt(-.08);
        p.glow=.75;p.close=0;p.smile=.85;p.brow=.18;break;
      case "confused":
        tilt(.14+.03*cos(2*t));left(-42,76,"relax",.32);p.brow=-.7;p.mouth=.21;break;
      case "nervous":{
        const tremble=.9*sin(15*t);
        left(-22+tremble,66,"grip",.48);right(22+tremble,66,"grip",-.48);
        p.sweat=.87;p.frown=.8;p.brow=-.6;tilt(-.06+.04*w);break;
      }
      case "down":nod(12);p.close=.56;p.frown=1;tilt(-.065);break;
      case "touched":
        heart(b);
        p.tears=.58;p.blush=.74;p.hearts=.63;tilt(.13);break;
      case "love":
        heart(2*pulse);
        tilt(-.105+.036*b);p.blush=.52;p.hearts=1;smile(.8*pulse);break;
      case "serious":folded();p.brow=.84;p.frown=.7;nod(3*b);break;
      case "sunglasses":{
        const push=ease((t-.45)/.35),lower=ease((t-1.08)/.7);
        p.glasses=ease((t-.32)/.32);
        right(51+9*sin(PI*lower),-28-3*push+112*lower,"point",-.35);
        if(lower>.01)p.rightArm.splice(2,2,"relax",-.37,"point",lower);
        left(-49,82,"relax",.32);tilt(-.05+.04*b);p.glow=.47*push;break;
      }
      case "cat":
        p.cat=1;left(-53+2*b,8+9*w,"paw",-.31);right(53+2*w,8-9*sin(t*3.6-.3),"paw",.31);
        tilt(.07+.085*w);p.wink=pulse;p.smile=1;p.blush=.45;break;
      case "ignite":
        left(-56+3*w,-14+3*b,"open",-.4+.08*w);right(56-3*w,49+5*cos(2.3*t-.54),"open",.62);
        p.glow=1.25;p.mouth=.88;p.brow=.46;tilt(.08+.03*b);nod(-4);
        p.hair+=.09*w;p.flare=8*w;p.y=-18*(1+sin(t*3));break;
      case "cute":
        tilt(.12+.05*b);
        p.wink=1;p.smile=1;p.mouth=.61;p.glow=.55;break;
      case "smile":
        p.mouth=0;p.smile=1;p.close=1;p.blush=.36;
        left(-50,84,"relax",.28);right(50,84,"relax",-.28);
        tilt(.095+.045*b);break;
      case "sad":
        p.frown=1;p.brow=-.86;
        tilt(-.12);p.tears=.68;nod(5);break;
      case "cry":
        p.close=1;p.tears=1;p.brow=-1;p.frown=1;
        p.mouth=.56+.28*b;nod(6+3*sin(7*t));break;
      case "sweat":
        p.sweat=1;p.brow=-.43;tilt(-.11);right(53+3*w,-14+3*b,"fist",-.32+.1*w);break;
      case "angry":
        left(-46,80,"fist",.25);right(46,80,"fist",-.25);
        p.brow=.9;p.pout=1;p.blush=.85;nod(3*w);p.hair+=.04*w;break;
      case "disdain":folded();p.close=.49;p.frown=1;tilt(-.09);break;
      case "blank":p.mouth=.2;nod(-3);p.close=.16;p.idea=.4*pulse;tilt(.055);break;
    }
  }

  // Shoulders lead a reach, while the eyes track the object independently.
  // Positive yaw faces screen-right and a positive pitch looks down.
  function attention(p,name,t){
    const w=sin(2.1*t), b=sin(1.47*t-.7), scan=sin(3.1*t);
    // Keep the tool contacts together even for props authored in profile.
    if(p.prop)p.bodyYaw=max(-.46,min(.46,p.bodyYaw));
    function look(yaw,pitch,gx,gy,body=p.bodyYaw){
      p.yaw=yaw;p.pitch=pitch;p.bodyYaw=body;
      p.gazeX=gx;p.gazeY=gy;
    }
    if(stride.test(name)){
      const side=p.turn/(name.startsWith("run") ? .92 : .84);
      const front=max(0,1-abs(side)-p.rear);
      look(p.yaw,.07*front+(.08+.02*w)*abs(side),
        .8*side+front*(.18+.06*w),.13*abs(side)+.08*front);
      return;
    }
    switch(name){
      case "game":{
        const glance=ease((.39-abs(t%2.56-.9))/.26);
        look(-.46+.035*b+.08*glance,.13+.57*glance,-.72+.46*glance+.18*scan,-.24+1.14*glance);
        p.close=.13*glance;break;
      }
      case "code":look(-.45+.035*w,.52+.09*b,-.66+.23*scan,.74+.15*b);break;
      case "draw":case "write":
        look(-.36+.14*p.nib,.85+.03*w,.8*p.nib-.13,.96);p.close=.15;break;
      case "book":look(-.36+.045*b,.78+.04*w,-.13+.66*sin(3.45*t),.87+.04*scan);p.close=.11;break;
      case "phone":look(-.41+.035*w,.76+.05*b,-.24+.1*w,.84+.1*scan);break;
      case "fix":look(.34+.04*w,.68+.04*b,.2+.11*w,.9);break;
      case "search":look(-.32+.12*scan,.02,-.53+.42*scan,.07*w);break;
      case "cake":{
        const bite=ease((.44-abs(t%2.85-1.59))/.31);
        look(-.42+.045*bite,.36+.17*bite,-.49+.36*bite,.84-.48*bite);
        p.headY+=5*bite;
        p.smile=1;p.close=bite;break;
      }
      case "download":look(-.32+.03*b,.65+.055*p.glow,-.23+.1*w,.89);break;
      case "sleep":look(-.44+.018*b,.42,-.49,.72);break;
      case "pillow":look(-.44+.04*w,.42+.04*b,-.19,.85);break;
      case "sit":look(.28+.09*sin(1.47*t-.26),.19+.12*w,.52*w,.32*w,.27+.07*b);break;
      case "perch":look(-.34+.1*b,.2,-.58+.32*b,.34,-.24);break;
      case "lean":look(-.32+.045*w,.1,-.55,.15,-.34);break;
      case "peek":look(-.42+.06*w,.015,-.8+.13*w,.22*b,-.38);break;
      case "lift":look(.28+.08*w,-.13,-.38+.18*b,-.28,.31+.04*b);break;
      case "watch":look(-.38,-.08,-.78+.08*w,-.19,-.34);break;
      case "sunglasses":look(-.33+.04*b,-.16,-.62,-.14,-.34);break;
      case "thinking":look(-.33+.04*w,-.28,-.69,-.71,-.31);break;
      case "shy":look(.29+.045*w,.43+.06*b,.46+.22*b,.46+.17*w,.3);break;
      case "daydream":look(.31+.065*b,-.32,.68+.17*b,-.89,.31);break;
      case "doze":look(.34+.03*w,.21+.5*p.close,.26,.83,.28);break;
      case "down":look(-.33+.03*w,.62,-.32,1,-.34);break;
      case "nervous":look(-.26+.07*scan,.21,.72*sin(5*t),.21,-.28);break;
      case "disdain":look(-.345+.03*b,-.12,.69,.28,-.35);break;
      case "proud":look(.31+.035*b,-.22,.38,.16,.32);break;
      case "yawn":look(-.33+.04*w,-.18,-.23,-.47,-.32);break;
      case "hair":look(.33+.04*w,.16-.12*cos(3.4*t),.74,.38-.41*cos(3.4*t),.32);break;
      case "stretch":look(.30+.055*w,-.28,.37+.12*w,-.69,.30+.05*b);break;
      case "sad":look(-.33+.03*w,.42,-.39,.68,-.34);break;
      case "cry":look(-.28+.04*w,.26,-.18,.72,-.26);break;
      case "angry":look(.30+.04*scan,.08+.04*w,-.46,.1,.33);break;
      case "serious":look(-.34+.025*b,.06,.38,-.14,-.34);break;
      case "blank":look(.24+.02*b,.08,.46+.05*w,.19,.22);break;
      case "startled":look(-.32+.05*scan,-.09,-.66,-.23,-.34);break;
      case "surprise":look(.32+.05*w,-.1,.53,-.14,.34);break;
      case "sweat":look(-.33+.03*w,.1,-.73,.13,-.34);break;
      case "confused":look(.31+.05*b,-.19,-.38+.26*b,-.31,.34);break;
      case "ignite":look(-.32+.05*b,-.18,-.63+.14*b,-.41,-.35);break;
      // Counter the head turn with the eyes for direct interactions.
      case "wave":look(-.23+.04*w,-.06,.32+.06*b,-.09,-.34);break;
      case "cute":look(.25+.045*b,-.05,-.37,.02,.32);break;
      case "smile":look(-.24+.04*b,.06,.23,.03,-.28);break;
      case "talk":look(.25+.055*b,.04*w,-.3+.1*b,.04,.31+.04*w);break;
      case "hear":look(.29+.045*b,-.11,-.38,-.13,.33);break;
      case "cling":look(-.24+.045*w,-.08,.27,-.13,-.31);break;
      case "pet":look(.24+.05*w,.21,-.28,.16,.27);break;
      case "poke":look(-.28+.05*w,-.04,.41,.03,-.36);break;
      case "love":look(.24+.04*b,.03,-.29,-.06,.28);break;
      case "touched":look(-.22+.04*w,.12,.32,-.11,-.32);break;
      case "expect":look(.24+.04*w,-.15,-.33,-.32,.33);break;
      case "happy":look(-.25+.06*w,-.13,.27+.09*b,-.1,-.30+.05*b);break;
      case "cat":look(.25+.055*w,.04,-.28+.08*w,.1,.30+.05*b);break;
    }
  }

  // Match the portrait's projection before solving the elbow. The first
  // two coordinates are landmarks on the 1086 px master, not wrist poses.
  function faceContacts(p,name,t){
    function touch(x,y,shape,angle,dx,dy){
      const depth=1-((x-543)/420)**2;
      const u=.28*(x-543+78*p.yaw*depth),v=.28*(y-685+22*p.pitch*depth);
      const tilt=p.tilt+.025*p.gazeX;
      return [
        p.headX+3.1*p.gazeX+3*p.yaw+u*cos(tilt)-v*sin(tilt)+dx,
        p.headY+1.7*p.gazeY+2*p.pitch+u*sin(tilt)+v*cos(tilt)+dy,
        shape,angle,
      ];
    }
    switch(name){
      case "cute":p.rightArm=touch(710,590,"peace",.23,1,15+1.5*cos(2.3*t));break;
      case "poke":p.leftArm=touch(405,595,"point",.23,-8,14+1.5*sin(3.6*t));break;
      case "thinking":case "confused":
        p.rightArm=touch(615,658,"point",-.25,8,14+sin(3.6*t));break;
      case "yawn":p.leftArm=touch(560,616,"fist",.22,-5,19-14*p.mouth);break;
      case "sad":case "cry":{
        const beat=t*(name==="cry"?7:4);
        p.leftArm=touch(415,575,"rub",.36,3*sin(beat),4+3*cos(beat));
        if(name==="cry")p.rightArm=touch(685,570,"rub",-.36,-3*sin(beat-.8),4+3*cos(beat-.8));
        break;
      }
    }
  }

  // A gesture shifts weight over one leg. Keep the shoes on their original
  // marks while the knees yield and the shoulders follow the working wrist.
  function balance(p,t){
    const ly=p.leftArm[1],ry=p.rightArm[1];
    const reach=clamp((202-ly-ry)/148);
    const side=(ry-ly)/140;
    const shift=2.4*sin(2.42*t-.35)+side*4.4+1.8*sin(t*1.31);
    p.x+=shift;
    p.roll+=-.019*side+.008*sin(2.42*t-.84);
    const sink=1.1+1.1*sin(3.22*t+.4)+reach*1.45;
    p.y+=sink;
    p.hair+=.012*sin(2.42*t-1.3)-.035*side;
    p.flare+=shift*.36;
    p.headX+=.22*shift;
    p.headY-=.4*sink;
    for(const s of [-1,1]){
      const leg=s<0?p.leftLeg:p.rightLeg;
      // Both knees follow a tenth of the torso shift in screen space.
      leg[0]+=p.roll*143-shift*.9;
      leg[1]-=sink*.54;
      leg[2]-=shift-p.roll*189;
      leg[3]-=sink+p.roll*20*s;
      leg[4]-=p.roll;
    }
    if(!p.prop){
      for(const s of [-1,1]){
        const arm=s<0?p.leftArm:p.rightArm;
        const free=arm[2]==="relax" ? 1:.55;
        arm[0]+=free*(1.8*sin(3.2*t+s*.68)-shift*.23);
        arm[1]+=free*(1.8*cos(3.2*t+s*.56)+s*side*2);
        arm[3]+=free*.053*sin(4*t+s);
      }
    }
  }
  const shoulderX=25,shoulderY=26,maxReach=64;
  const tuckedPoses=new Set(["thinking","confused","yawn","shy","love","touched","expect","cry","sad","cat","cling"]);
  // The magnifier leaves the right hand free. Other grips move with the prop.
  function elbowRoom(p,name){
    if(p.peek||p.ledge)return;
    const low=tuckedPoses.has(name)?30:36;
    for(const s of [-1,1]){
      if(p.prop&&!(p.prop==="search"&&s===1))continue;
      const h=s<0?p.leftArm:p.rightArm;
      const x=h[0]-s*shoulderX,y=h[1]-shoulderY,d=Math.hypot(x,y);
      // Tight chin, cheek and heart contacts bend towards the viewer.
      // Leave that depth to the IK instead of pushing the hands sideways.
      if(d<low&&tuckedPoses.has(name)&&abs(h[0])<46)continue;
      if(!d||(d>=low&&d<=maxReach-2))continue;
      const reach=d<low?low:maxReach-2+2*Math.tanh((d-maxReach+2)/2);
      h[0]=s*shoulderX+x*reach/d;h[1]=shoulderY+y*reach/d;
    }
  }
  const armAngles=new WeakMap();
  function blend(from,to,phase){
    const u=ease(phase);
    if(u>=1)return to;
    const lerp=(a,b)=>typeof b==="number"?(a??0)+(b-(a??0))*u:u<.5?a:b;
    const p={};
    for(const k in to){
      p[k]=Array.isArray(to[k])?to[k].map((v,i)=>lerp(from[k][i],v)):lerp(from[k],to[k]);
    }
    // Fade the prop in as the wrists settle. For an exchange, put
    // the first tool away and use the middle of the beat to change grips.
    let start=0,end=1;
    if(from.prop!==to.prop){
      const exchange=from.prop&&to.prop;
      const leave=from.prop&&(!to.prop||phase<.5);
      const obj=leave?from:to;
      const amount=exchange?abs(1-2*phase):leave?1-phase:phase;
      const drift=sin(PI*amount)**2;
      const dx=-obj.bodyYaw*2*drift,dy=1.2*drift;
      p.prop=obj.prop;p.propAngle=obj.propAngle;
      p.propX=obj.propX+dx;p.propY=obj.propY+dy;
      p.weight=obj.weight*ease((amount-.30)/.70);
      // The tool artwork and the contacts must sample the same instant.
      p.t=obj.t;
      if(from.prop)start=exchange?.21:.42;
      if(to.prop)end=exchange?.79:.58;
    }
    // Interpolate the shoulder angle and reach separately. A straight line
    // from hip to cheek would pull the wrist through the shoulder.
    const angles=armAngles.get(from)||{};
    armAngles.set(from,angles);
    for(const s of [-1,1]){
      const k=s<0?"leftArm":"rightArm";
      const a=from[k],b=to[k],h=p[k];
      const rise=a[1]-b[1];
      const lag=(s<0?.035:.097)*(1-abs(p.turn));
      const progress=(phase-start)/(end-start);
      const z=ease((progress-lag)/(1-lag));
      const arc=4*z*(1-z);
      const ax=a[0]-s*shoulderX,ay=a[1]-shoulderY,bx=b[0]-s*shoulderX,by=b[1]-shoulderY;
      const begin=Math.atan2(ax,ay);
      let sweep=Math.atan2(bx,by)-begin;
      sweep-=2*PI*Math.round((sweep-(angles[k]||0))/(2*PI));
      angles[k]=sweep;
      const angle=begin+sweep*z;
      const radius=Math.hypot(ax,ay)*(1-z)+Math.hypot(bx,by)*z;
      h[0]=s*shoulderX+radius*sin(angle);
      h[1]=shoulderY+radius*cos(angle);
      // Fold the elbow through the sweep. Allow more room over the chest
      // than outside the silhouette, keeping both endpoints exact.
      if(!from.prop&&!to.prop&&!from.peek&&!to.peek&&!from.ledge&&!to.ledge){
        const chord=a[0]+(b[0]-a[0])*z;
        const bend=h[0]-chord,room=s*bend<0?14:5;
        h[0]=chord+room*Math.tanh(bend/room);
      }
      if(from.prop!==to.prop){
        const obj=p.prop===from.prop?from:to;
        const hold=obj===from?1-z:z;
        h[0]+=(p.propX-obj.propX)*hold;
        h[1]+=(p.propY-obj.propY)*hold;
      }
      const r=ease((progress-.13)/.87);
      const diff=b[3]-a[3];
      h[3]=a[3]+(diff>PI?diff-2*PI:diff<-PI?diff+2*PI:diff)*r-s*arc*rise*.0016;
      h[2]=b[2];h[4]=a[5]<.5?a[4]:a[2];h[5]=ease((progress-(rise>0?.25:.1))/.63);
    }
    const settle=sin(PI*phase)**2;
    if(!from.sit&&!to.sit&&!from.turn&&!to.turn){
      p.y+=settle*3.2;
      p.headY+=settle*1.7;
      for(const s of [-1,1]){
        const l=p[s<0?"leftLeg":"rightLeg"];
        l[1]-=settle*1.5;l[3]-=settle*3.2;
      }
    }
    if(p.rear>0 && p.rear<1){
      const side=Math.sign(from.turn||to.turn||-1);
      p.turn+= (side-p.turn)*sin(PI*p.rear);
      p.back=p.rear>=.5;
      p.yaw+=(side*.52-p.yaw)*sin(PI*p.rear);
      p.bodyYaw+=(side*.48-p.bodyYaw)*sin(PI*p.rear);
    }
    window.chibiBlendFeet(from,to,p,u);
    return p;
  }
  // Quarter turns from the viewer. Keep the steering clock separate
  // from the stride clock so a new bend can start at the current angle.
  const directions={runFront:0,runRight:1,runBack:2,runLeft:-1};
  function steer(previous,target){
    const start=previous?.angle ?? target;
    let sweep=target-start;
    if(abs(sweep)>2)sweep-=4*Math.sign(sweep);
    const duration=.10+.085*abs(sweep);
    return {
      angle:start,lead:previous?.lead ?? (target===1?1:-1),sweep,duration,elapsed:0,
      sample(offset){
        const a=start+sweep*ease((this.elapsed+offset)/duration);
        return abs(a)>2?a-4*Math.sign(a):a;
      },
    };
  }
  return function(){
    let name="idle",t=0,time=0,entry=0,duration=0,from=null,last={...neutral(0),t:0};
    let heading=null;
    let nextBlink=1.75,blinkStart=-1,dx=0,dy=0;
    let idleTime=0,ambient=false,automaticAt=7;
    const quietPoses=["hear","watch","smile","hair","daydream","shy"];
    const edge=name=>name==="perch"||name==="peek";
    const release=name=>name==="sleep"?.74:edge(name)?.68:name==="sit"?.6:
      name==="cry"||name==="stretch"||name==="hair"||name==="cat"?.72:
      stride.test(name)?.4:props.has(name)?.49:name==="lift"?.36:.42;
    function pose(next,auto=false){
      if(!Object.hasOwn(lengths,next))next="idle";
      if(next===name){if(!auto)ambient=false;return}
      const running=!!heading;
      heading=Object.hasOwn(directions,next)?steer(heading,directions[next]):null;
      if(running && heading){
        name=next;
        return;
      }
      const gait=stride.test(next)&&stride.test(name);
      from=last;entry=0;
      if(next==="idle")duration=release(name);
      else if(gait)duration=.21;
      else if(stride.test(next))duration=.265;
      else duration=next==="poke"?.285:next==="sleep"?.68:props.has(next)?.52:.425;
      if(edge(next)||edge(name)||next==="sit"||name==="sit")duration=max(duration,.65);
      if(from.back!==next.endsWith("Back"))duration=max(duration,running||heading ? .32 : .63);
      if(name==="sleep"||next==="sleep")duration=max(duration,.74);
      if(from.prop&&props.has(next))duration=max(duration,.77);
      if(next==="cry"||next==="hair"||name==="cry")duration=max(duration,.61);
      if(!gait||name.slice(0,3)!==next.slice(0,3))t=0;
      name=next;ambient=auto;idleTime=0;
    }
    function update(dt,rate,focus,mouth,quiet,speaking){
      const delta=dt*.001*rate/window.CHIBI_RATE;
      t+=delta;time+=delta;entry+=delta;
      if(ambient&&(speaking||quiet))pose("idle");
      if(lengths[name]&&t>=lengths[name]-release(name))pose("idle");
      if(name==="idle"){
        idleTime=speaking||quiet?0:idleTime+delta;
        if(idleTime>automaticAt){
          automaticAt=7+Math.random()*6;
          pose(quietPoses[Math.floor(Math.random()*quietPoses.length)],true);
        }
      }
      if(heading?.sweep){
        heading.elapsed+=delta;
        heading.angle=heading.sample(0);
        if(heading.elapsed>=heading.duration)heading.sweep=0;
      }
      let p=neutral(time);
      gesture(p,name,t,heading);
      attention(p,name,t);
      faceContacts(p,name,t);
      if(p.motion&&p.stance)balance(p,t);
      if(p.motion)elbowRoom(p,name);
      p.t=t;
      if(from){
        if(entry>=duration)from=null;
        else p=blend(from,p,entry/duration);
      }
      for(const side of ["left","right"]){
        const v=side+"Velocity",k=side+"Arm";
        const prev=last[v]||[0,0];
        const a=1-Math.exp(-delta/.062);
        p[v]=prev.map((speed,i)=>delta>0?speed+a*(min(480,max(-480,(p[k][i]-last[k][i])/delta))-speed):speed);
      }
      last=p;
      if(time>nextBlink){
        blinkStart=time;
        nextBlink=time+(quiet?3.95:2.9+Math.random()*2.7);
      }
      const blinkTime=time-blinkStart;
      const blink=ease(blinkTime/.088)*ease((.245-blinkTime)/.127);
      const smooth=1-Math.exp(-dt/92);
      dx+=((focus?.x||0)-dx)*smooth;dy+=((focus?.y||0)-dy)*smooth;
      const follow=p.follow;
      const displayed={...p,time,close:max(p.close,blink),
        gazeX:min(1,max(-1,p.gazeX+dx*follow)),gazeY:min(1,max(-1,p.gazeY+dy*follow))};
      // Follow the target with a small nod without shearing the painted eyes.
      displayed.headX+=3.1*displayed.gazeX+3*p.yaw;
      displayed.headY+=1.7*displayed.gazeY+2*p.pitch;
      displayed.tilt+=.025*displayed.gazeX;
      if(name!=="sleep"&&mouth>.06)displayed.mouth=clamp(mouth);
      return {p:displayed,action:ambient?"idle":name,fast:!!from||blink>.01||name!=="idle"&&name!=="sleep"||speaking};
    }
    return {pose,update};
  };
})();
