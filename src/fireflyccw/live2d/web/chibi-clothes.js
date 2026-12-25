"use strict";

// Neck-local wardrobe. The same wrist and ankle coordinates drive every outfit.
window.createChibiClothes = function ({c,fine,white,skin,gold,path,line,oval,grad,at,bow,spark}) {
  const {atan2,cos,sin,hypot,abs,min,max} = Math;
  const ink="#462d39", ivory="#fff4df", honey="#ffde85", green="#386145";
  const colors={
    default:[white,"#dfd3e3"], jk:[white,"#e3d6e3"], winter:["#b1b9e3","#848db9"],
    pajama:["#ffb6c2","#de8095"], home:["#fff9ed","#e9d6c2"],
    maid:["#59414b","#382532"], holiday:["#b13e4c","#761c35"],
  };

  function gem(x,y,r,fill=gold){
    oval(x,y,r,r*1.08,fill,"#724430",1.5);
    oval(x-r*.28,y-r*.42,r*.42,r*.34,"#fff7cf");
  }

  const pjWhite="#fcf8fa";
  // Half-width of the crop and its sewing line in the 1086 x 1448 portrait.
  // Follow the inside of each armhole, then the individual pleats / scallops.
  const torsoCuts={
    default:[252,
      "M520 689Q503 680 487 690L502 715Q484 704 471 714L408 752Q399 759 419 769Q429 783 453 783"+
      "Q459 793 470 800Q466 813 448 829Q426 842 426 875Q432 909 446 918L438 942Q393 974 352 1083"+
      "L330 1092Q300 1154 298 1210L401 1128L403 1110L423 1113L424 1108L468 1115Q491 1121 518 1122"+
      "Q546 1127 575 1124L575 1119L619 1117L619 1121Q657 1120 679 1111L679 1130L782 1212"+
      "Q784 1148 754 1090L743 1082Q701 977 662 942L658 915Q692 858 655 829L637 806L643 794"+
      "Q673 789 680 772L683 767Q694 763 699 752L639 716Q629 708 612 713L625 690Q610 682 595 691"+
      "L593 700L594 689Z"],
    jk:[216,
      "M522 689L519 701Q513 690 499 696L425 729Q418 733 421 746L430 742Q456 761 450 829L451 868"+
      "Q446 876 436 893Q432 900 442 909L436 936Q382 1000 340 1113Q352 1121 373 1126L372 1135"+
      "Q393 1142 432 1146L432 1152Q461 1158 513 1156L513 1159Q552 1162 593 1155Q637 1156 676 1148"+
      "L675 1143Q701 1140 722 1131L722 1126Q742 1121 750 1114Q705 995 656 937L653 912Q669 903 660 889"+
      "Q650 874 651 864Q658 796 651 764L680 740L688 747Q696 733 681 730L610 695Q601 691 595 698"+
      "L596 689Z"],
    maid:[252,
      "M519 689Q500 684 507 707Q493 711 486 720C450 690 424 714 441 745Q436 772 455 781"+
      "Q440 809 467 821Q455 851 462 884L458 915Q440 920 433 947Q402 945 398 978L401 994"+
      "Q379 1000 382 1026L375 1038Q380 1055 349 1085L323 1095L309 1102Q285 1121 308 1133"+
      "Q312 1142 324 1141Q332 1171 367 1165Q384 1197 420 1185Q427 1188 431 1184Q451 1210 478 1193"+
      "Q485 1197 493 1193Q515 1213 537 1198Q542 1199 548 1197Q571 1213 599 1192Q605 1195 614 1191"+
      "Q643 1208 661 1185Q665 1188 670 1186Q704 1194 718 1165Q741 1171 758 1143Q772 1144 774 1133"+
      "Q802 1121 772 1101L764 1096Q725 1077 719 1022Q718 1005 703 997L699 995Q711 955 663 949"+
      "Q658 927 644 915L643 884Q654 866 652 821Q679 811 664 781Q687 766 673 746"+
      "C701 718 675 689 638 720L613 708Q621 683 603 689Z"],
    winter:[216,
      "M523 690L454 676Q407 663 417 720Q383 761 418 781Q443 795 464 805Q440 880 415 927"+
      "Q368 1015 380 1020L367 1056Q345 1055 343 1078Q318 1098 350 1120Q359 1137 378 1132"+
      "Q391 1147 411 1140Q433 1157 455 1145Q473 1157 490 1148Q513 1159 534 1149Q555 1159 577 1146"+
      "Q602 1158 621 1144Q644 1156 662 1141Q684 1149 699 1132Q723 1138 730 1117Q758 1111 742 1079"+
      "Q740 1054 722 1054L709 1021Q717 1005 686 950Q660 904 641 850Q666 847 670 839Q686 846 708 832"+
      "Q712 812 681 778Q721 750 689 708Q707 657 671 662L564 706Z"],
    home:[192,
      "M522 689Q522 697 510 697Q490 683 472 713Q443 724 451 784L458 805Q453 822 451 855L392 977"+
      "Q385 998 391 1012Q381 1022 377 1049Q376 1062 410 1064Q483 1078 611 1072Q697 1070 712 1056"+
      "Q725 1050 709 1011Q724 999 702 954L659 854Q658 809 653 800Q671 727 642 715Q622 687 603 697"+
      "Q594 696 595 689Z"],
    holiday:[288,
      "M525 692Q499 674 468 691Q435 691 430 723Q403 740 425 776L403 801Q405 820 423 824"+
      "Q434 846 458 844Q457 893 465 907L462 934Q393 987 333 1095Q281 1089 285 1117Q248 1130 282 1159"+
      "Q290 1188 322 1182Q341 1210 373 1199Q392 1219 415 1213Q431 1222 447 1214Q467 1229 492 1220"+
      "Q519 1237 544 1224Q586 1243 613 1218Q642 1228 667 1209Q694 1221 726 1198Q746 1208 768 1188"+
      "Q794 1190 801 1160Q833 1138 814 1116Q813 1098 766 1093Q712 979 651 933L647 906"+
      "Q655 891 655 844Q685 843 691 822Q707 819 709 802L685 775Q710 741 682 722Q681 695 649 691"+
      "Q621 675 599 691Z"],
    pajama:[192,
      "M533 690C504 669 403 694 436 739L447 745Q447 773 475 785Q467 846 432 907Q403 961 377 1033"+
      "Q368 1051 418 1062Q473 1081 551 1079Q568 1079 572 1072Q579 1081 646 1075Q724 1063 721 1045"+
      "Q711 990 681 919Q655 864 656 786Q683 769 676 745C720 707 615 669 597 689Z"],
  };
  // The master has a few narrow wedges of skirt hidden by the resting
  // cuffs. Carry the last visible texels out to the new silhouette, only
  // between the measured contacts. This runs once, inside the garment mask.
  function extendPleat(ctx,ref,side,edge){
    for(let i=1;i<edge.length;i++){
      const [x0,y0]=edge[i-1], [x1,y1]=edge[i];
      for(let y=y0;y<y1;y++){
        const x=x0+(x1-x0)*(y-y0)/(y1-y0);
        const span=4+38*smooth((y-edge[0][1])/14);
        ctx.drawImage(ref,x+(side<0?0:-4),y,4,1,x+(side<0?4-span:-4),y,span,1);
      }
    }
  }
  const sprites=new WeakMap();
  function getTorsoSprite(key,ref){
    const cached=sprites.get(ref);
    if(cached?.key===key)return cached;
    const [half,cut]=torsoCuts[key];
    const canvas=document.createElement("canvas");
    canvas.width=2*half;
    canvas.height=580;
    const ctx=canvas.getContext("2d");
    ctx.translate(half-543,-650);
    const shape=new Path2D(cut);
    ctx.lineJoin="round";
    ctx.lineWidth=6;
    ctx.strokeStyle=ink;
    ctx.save();
    // Leave the neck open where the moving chin meets the exposed skin.
    ctx.beginPath();
    ctx.rect(0,0,1086,1448);
    ctx.rect(516,682,83,14);
    ctx.clip("evenodd");
    ctx.stroke(shape);
    ctx.restore();
    ctx.clip(shape);
    ctx.drawImage(ref,0,0);
    if(key==="holiday"){
      extendPleat(ctx,ref,-1,[[436,967],[400,1025],[377,1053],[344,1090]]);
      extendPleat(ctx,ref,1,[[664,969],[699,1028],[721,1054],[732,1070],[735,1074],[738,1080],[752,1093]]);
    }else if(key==="default"){
      extendPleat(ctx,ref,-1,[[393,1022],[390,1036],[376,1056],[355,1086]]);
      extendPleat(ctx,ref,1,[[702,1015],[704,1038],[719,1063],[735,1082]]);
    }
    const sprite={key,canvas,half};
    sprites.set(ref,sprite);
    return sprite;
  }

  function frontTorso(key,p){
    const {canvas,half}=getTorsoSprite(key,p.reference);
    const yaw=garmentYaw(p), time=p.time||0, sit=p.sit||0;
    const left=smooth((83-p.leftArm[1])/110), right=smooth((83-p.rightArm[1])/110);
    const flare=Math.tanh((p.flare||0)/8);
    const sway=5*(p.wind||0)+2.5*(left-right)+1.6*flare+.45*sin(time*2.2);
    const lift=.8*(left+right)+.5*sin(time*2);
    const height=1-.09*sit-.025*flare;
    const scale=.28, radius=half*scale;
    // The collar moves with the chest, the top of the neck with the jaw.
    const shift=16*yaw;
    const chin=p.headX||0;
    path("M"+(chin-9)+" -12L"+(chin+13)+" -12L"+(shift+13)+" 12L"+(shift-8)+" 12Z",
      grad(-6,10,skin,"#f4bca8",skin),ink,1.65);
    c.save();
    c.translate(0,-lift);
    c.transform(1,-.022*yaw,sway/137,height,0,0);
    const top=(650-685)*scale, length=canvas.height*scale;
    if(!yaw&&!flare&&!sit){
      c.drawImage(canvas,-radius,top,2*radius,length);
    }else{
      // Project 24 meridians horizontally. The centre travels with the
      // chest while the silhouette stays close to the original hip sockets.
      const width=cos(.58*yaw);
      const project=t=>radius*t*width+shift*cos(t*Math.PI*.5);
      const step=canvas.width/24;
      const spread=(.038*flare+.052*sit)*radius/137;
      // Adjacent columns fan apart slightly at the hem. Cover that extra
      // distance as well, retaining at least .75px of overlap at both ends.
      const margin=.375+max(spread*(length+top),spread*top)/24;
      for(let i=0;i<24;i++){
        const t=i/12-1, x=project(t), dx=project(t+1/12)-x;
        const u=t+1/24;
        // Extend the source by the same fraction as the 0.75px overlap.
        // That keeps fine vertical embroidery registered across columns.
        const pad=margin/dx;
        c.save();
        c.transform(1,0,spread*u,1,0,0);
        c.drawImage(canvas,(i-pad)*step,0,(1+2*pad)*step,canvas.height,
          x-margin,top,dx+2*margin,length);
        c.restore();
      }
    }
    c.restore();
  }

  // Join the seat behind both knees, below the draped shirt.
  function trousers(key,p){
    if(key==="home"||key==="pajama"){
      const knit=key==="home";
      const [lx,ly]=p.leftLeg,[rx,ry]=p.rightLeg;
      const low=min(127,(ly+ry)*.5);
      const seat=new Path2D();
      seat.moveTo(-36,84);
      seat.quadraticCurveTo(lx-24,low,lx,low);
      seat.quadraticCurveTo(0,low+7,rx,low);
      seat.quadraticCurveTo(rx+24,low,36,84);
      seat.closePath();
      c.save();c.globalAlpha*=smooth(p.sit*2);
      path(seat,grad(88,low,knit?"#819079":"#df7e96",knit?"#b5c4ac":"#ffacbd"),ink,1.8);
      c.restore();
    }
  }

  function torso(key,p){
    const turned=p.turn||0, sit=p.sit||0;
    if(!p.back)return frontTorso(key,p);
    // The back has no portrait. Keep the articulated rear panels and folds.
    const bodyYaw=garmentYaw(p);
    const frontShift=17.5*bodyYaw;
    const faceWidth=cos(.59*bodyYaw);
    const time=p.time||0, air=p.wind||0;
    const liftA=min(1,max(0,(93-p.leftArm[1])/116));
    const liftB=min(1,max(0,(93-p.rightArm[1])/116));
    const kA=min(1,max(0,(144-p.leftLeg[1])/54));
    const kB=min(1,max(0,(144-p.rightLeg[1])/54));
    const raise=(liftA+liftB)/2;
    const sway=air*7+(liftA-liftB)*2.7+sin(time*2.2)*.45+(p.flare||0)*.28;
    const spring=min(1,abs(p.flare||0)*.07+abs(air)*.42+abs(p.y)*.009);
    const tilt=turned*4+(liftB-liftA)*1.7;
    const waist=tilt*.35+sway*.17;
    const height=1.5*raise+sin(time*2)*.55;
    function point(x,y){
      const u=min(1.2,max(0,(y-50)/78));
      const side=min(1,max(0,.5+x/104));
      const knee=(1-side)*kA+side*kB;
      const edge=abs(x)/68;
      const wave=sin(time*5.1+x*.091);
      const rise=height+u*(sit*12+knee*(4+4*edge)+spring*(2+3*edge+wave*2));
      const lateral=waist+u*u*sway+x*u*(.1*spring+.14*sit);
      // Centre embroidery follows the front of a rounded section. The
      // outline stays near the hips as the surface rolls around either side.
      const radius=43+26*smooth((y-51)/67);
      const t=min(1,abs(x)/radius);
      const far=max(0,-Math.sign(x)*bodyYaw);
      const volume=faceWidth+(.12*bodyYaw**2-.09*far)*t;
      const depth=frontShift*(1-.9*smooth(t));
      return [x*volume+lateral+depth,y-rise-bodyYaw*x*.04*(1-u)];
    }
    const q=(x,y)=>point(x,y).join(" ");
    function panel(d,fill,edge=ink,w=2.1){
      // The SVG control points are authored in the neutral sewing pattern.
      const shape=new Path2D(d.replace(/(-?\d+) (-?\d+)/g,(_,x,y)=>q(+x,+y)));
      if(fill){c.fillStyle=fill;c.fill(shape)}
      if(edge){c.strokeStyle=edge;c.lineWidth=w;c.stroke(shape)}
      return shape;
    }
    function fur(w,y,depth,r,lacy=false){
      // Trace the entire plush border once, with a second inset edge for
      // the soft mauve shadow. Lace has smaller scallops and embroidered holes.
      const n=lacy?12:w<54?9:10;
      const rim=(i,h)=>point(w*(2*i/n-1),y+depth*(1-(2*i/n-1)**2)+h);
      const strip=(offset,fill,stroke)=>{
        const band=new Path2D();
        band.moveTo(...rim(0,-r*.6));
        for(let i=0;i<n;i++)band.quadraticCurveTo(...rim(i+.5,-r*1.25),...rim(i+1,-r*.6));
        const [rx,ry]=rim(n,0);
        band.bezierCurveTo(rx+r*1.32,ry-r,rx+r*1.28,ry+r-offset,...rim(n,r*.7-offset));
        for(let i=n;i>0;i--){
          const dip=r*(lacy?1.48:1.12)+.45*sin(i*2.4);
          band.quadraticCurveTo(...rim(i-.5,dip-offset),...rim(i-1,r*.7-offset));
        }
        const [lx,ly]=rim(0,0);
        band.bezierCurveTo(lx-r*1.28,ly+r-offset,lx-r*1.32,ly-r,...rim(0,-r*.6));
        band.closePath();
        path(band,fill,stroke,2);
      };
      strip(0,"#ecdde5",ink);
      strip(r*.38,"#fffafa",null);
      if(lacy)for(let i=0;i<n;i++){
        oval(...rim(i+.5,4),1.45,1.45,"#c7a9bd");
        for(const s of [-1,1])oval(...rim(i+.5+.29*s,3),.8,.8,"#c7a9bd");
      }
    }
    function pleat(x,y,end,bottom,shade){
      const a=point(x,y),b=point(end,bottom);
      const depth=2.1+spring*1.6+sin(x*.4+time*3)*.65;
      const cx=(a[0]+b[0])*.5-sway*.18;
      const cy=(a[1]+b[1])*.5;
      const shape=new Path2D();
      shape.moveTo(...a);shape.quadraticCurveTo(cx-depth*.5,cy,b[0]-depth,b[1]);
      shape.lineTo(b[0]+depth,b[1]);shape.quadraticCurveTo(cx+depth,cy,...a);
      c.fillStyle=shade;c.fill(shape);
    }
    const bodice=(fill)=>panel("M-29 9Q-40 20 -26 49L-28 71L29 71L28 43Q37 20 29 8L4 2Z",fill);
    // A short shoulder yoke closes the neck seam during a three-quarter
    // turn. It sits below the chin and behind the collar, so sleeves and
    // facial layers retain their original draw order.
    const bridgeFill={
      default:"#3d2934",jk:"#f8f1f5",maid:"#422937",winter:"#aeb8ed",
      home:"#fff6ea",holiday:"#98263e",pajama:"#ffabba"
    }[key]||"#f8f1f5";
    oval(3,3,12,10,skin,ink);
    panel("M-26 6Q-33 11 -31 19L-27 25Q-12 18 0 16Q14 18 28 25L32 19Q34 10 26 6L10 1L-10 1Z",
      bridgeFill,ink,1.8);
    if(key==="default"){
      panel("M-26 47Q-70 93 -69 146L-36 119L-16 98L38 126L68 147Q66 97 27 48Z",grad(62,146,"#291720","#553743"));
      panel("M-64 133L-61 106L-42 114ZM63 133L61 107L44 111Z","#27152299",null);
      bodice(grad(8,76,"#35232d","#593e48","#31202d"));
      const skirt=panel("M-26 64C-45 80 -50 96 -55 112L-47 114L-48 117L-35 120L-33 118L-21 120L-21 123L9 124L9 122L21 121L22 123L36 121L39 119L49 117L49 114L56 112Q46 86 28 64Z",grad(66,125,"#327882","#79bcb4","#ddf3d9","#fff3cf"));
      c.save();c.clip(skirt);
      for(let j=-4;j<=4;j++){
        const a=point(j*5,71),b=point(j*14-6,125);
        c.beginPath();c.moveTo(...a);c.lineTo(...b);
        c.strokeStyle="#4252639c";c.lineWidth=1.1;c.stroke();
      }
      for(const y of [84,89,94,99])oval(...point(3,y),.52,.52,honey);
      c.restore();
      for(const side of [-1,1]){
        // Paired lapels and long mint tabs meet under the brooch.
        const f=(a,b)=>q(3+a*side,b);
        const piece=(d,color,border,width)=>{
          const shape=d.replace(/(-?\d+) (-?\d+)/g,(_,x,y)=>f(+x,+y));
          path(shape,color,border,width);
        };
        piece("M18 25Q35 24 37 38Q43 59 29 71Q22 60 11 50L6 35Z",grad(32,71,"#563d44","#281824","#523641"),"#281722",1.4);
        piece("M9 40Q18 39 22 33Q22 39 27 42Q35 47 25 54L17 61Z",grad(35,62,"#337c79","#9bdbcc","#50979b"),"#dfbe8a",2.1);
        piece("M20 40Q18 44 24 45Q25 48 22 48Q18 50 18 55M21 48Q16 44 20 40",white,"#d7efde",.7);
        piece("M8 40Q16 37 22 33Q20 41 11 44Z",gold,"#795329",.75);
        piece("M8 84Q24 66 34 72Q44 78 48 92Q40 85 36 86Q39 97 21 111Q8 104 4 80Z",
          grad(69,111,"#317982","#74c5bd","#f6f5db"),"#6f747e",1.15);
        piece("M7 88Q11 102 21 108Q36 97 35 86M13 92Q19 93 19 104M13 92Q13 83 24 76Q34 79 47 92M15 93L31 101M9 84L13 92L6 97M36 81L33 91L40 98",null,white,1.7);
        piece("M25 87L29 90L26 96L21 93Z",honey,"#bb9048",.75);
        for(const y of [73,78,83,88])oval(...point(3+side*26,y),.48,.48,honey);
      }
    }else if(key==="jk"){
      panel("M-31 12Q-21 28 -26 49L-30 60Q-26 68 -20 68L27 68Q38 65 32 57L31 44Q28 25 38 12L8 4Z",
        grad(10,65,"#e5d7e4",white,"#fff9fc"),"#372336",1.65);
      panel("M-28 17L-23 32L-25 24ZM37 17L31 36L31 29ZM-19 65L-13 55L-15 66ZM23 59L28 66L23 67Z","#d3c0d3a6",null);
      const skirt=panel("M-28 69Q-46 95 -56 120L-47 124L-47 126L-31 129L-31 131L-10 132L-10 133L14 132L14 131L36 130L36 128L49 126L49 123L58 120Q47 91 32 69Z",grad(70,132,"#493d54","#625a70","#584f66"));
      c.save();c.clip(skirt);
      const seams=[-56,-46,-31,-9,14,36,49,58];
      for(let j=0;j<seams.length;j++){
        const end=seams[j]+sin(time*4+j*.6)*spring*1.5;
        const top=end*.53+2;
        const seam=point(top,69),edge=point(end,134);
        pleat(top,71,end+2,134,"#24182a56");
        c.beginPath();c.moveTo(...seam);c.quadraticCurveTo((seam[0]+edge[0])/2-sway*.2,97,...edge);
        c.strokeStyle="#281f32";c.lineWidth=1.45;c.stroke();
      }
      for(const x of [-52,-39,-20,2,25,43,54]){
        const [a,b]=point(x*.52+2,60),[u,v]=point(x,134);
        c.beginPath();c.moveTo(a,b);c.lineTo(u,v);c.strokeStyle="#ebbb8859";c.lineWidth=1.45;c.stroke();
      }
      for(const y of [74,87,103,116])line("M"+q(-62,y)+"Q"+q(1,y+10)+" "+q(62,y), "#f5bc8856",1.4);
      c.restore();
      panel("M-27 64Q2 71 31 64L32 72Q2 79 -28 72Z","#51475e","#291e31",1.5);
      for(const x of [-21,-10,2,15,26]){
        const y=67-Math.round(abs(x)*.11);
        line("M"+q(x,y)+"L"+q(x,y+8),"#edbd8b52",1.6);
      }
    }else if(key==="maid"||key==="holiday"){
      const snow=key==="holiday";
      bodice(snow?"#98263e":"#422937");
      if(snow){
        // Gold piping sits on the red shoulder yoke in the source design.
        line("M"+q(-31,34)+"Q"+q(-20,42)+" "+q(-11,42)+
          "Q"+q(0,49)+" "+q(11,42)+"Q"+q(21,42)+" "+q(31,34),honey,2.15);
        line("M"+q(-27,36)+"Q"+q(-20,40)+" "+q(-14,40)+
          "M"+q(27,36)+"Q"+q(20,40)+" "+q(14,40),"#fff1a2",.75);
      }
      fur(snow?65:61,snow?119:118,snow?19:18,snow?14:9,!snow);
      const skirt=panel(snow?
        "M-22 66C-39 75 -53 96 -63 115Q-60 122 -52 121Q-44 127 -36 127Q-31 133 -18 131Q-11 136 -2 133Q8 137 19 131Q30 135 38 127Q50 129 54 122Q65 124 66 114Q49 81 27 66Z":
        "M-26 62C-43 73 -54 96 -63 113Q-59 121 -50 124L-48 121Q-43 127 -31 130L-30 127Q-18 128 -6 133Q1 136 9 133Q17 129 30 128L31 131Q45 129 51 123L50 121Q58 121 65 114Q53 79 28 62Z",
        snow?grad(68,140,"#741c32","#af3946","#9f263a"):grad(68,135,"#35232d","#57404b","#59434f"));
      c.save();c.clip(skirt);
      for(let j=-3;j<=3;j++)pleat(j*8,66,j*18-1,139,snow?"#4b001a64":"#24132677");
      if(snow){
        panel("M-59 114Q-58 120 -51 119Q-45 119 -39 123Q-34 126 -26 124Q-20 123 -13 128Q-9 130 -3 128Q3 126 8 128Q15 131 21 126Q26 122 33 124Q40 127 46 121Q49 118 56 119Q63 119 66 114M-6 71L-19 103M12 71L24 103M-11 59L-10 69M20 58L18 70",null,honey,2.2);
        for(const side of [-1,1]){
          const [x,y]=point(3+side*24,109);
          at(x,y,0,()=>{
            path("M4 1L-2 -1Q-2 -5 -5 -6Q-3 -10 -7 -12Q-3 -13 0 -9L3 -9Q4 -5 7 -4Z",green,honey,1.6);
            for(const [u,v] of [[0,3],[5,4],[2,0]]){
              oval(u,v,2.5,2.5,grad(v-2,v+2,"#ff8491","#a00f26"),"#551e29",.8);
              oval(u-.6,v-.8,.85,.85,white);
            }
          },side*faceWidth,1);
          spark(...point(3+side*10,117),6,honey);spark(...point(3+side*46,109),7,honey);
        }
        spark(...point(3,106),10,honey);
      }
      c.restore();
      if(snow){
        panel("M-10 55L-9 68M20 55L18 68",null,"#d2a568",1.4);
        panel("M-23 63Q1 66 29 63L29 71Q3 74 -24 71Z","#3f6242",ink,1.6);
      }else{
        panel("M-23 56Q2 60 29 56L30 66Q3 72 -24 66Z",pjWhite,"#aa90a8",1.4);
        panel("M-23 57L-16 58L-18 67L-24 66ZM20 58L29 57L30 66L21 67Z","#ded0dd",null);
      }
      if(!snow)bow(waist,65,0,.95,white,"#eee4ed");
    }else{
      const knit=key==="home",coat=key==="winter";
      const base=coat?"#aeb8ed":knit?"#fff6ea":"#ffabba";
      const shade=coat?"#7981ad":knit?"#c7a98a":"#df8294";
      const hem=coat?124:110;
      panel(coat?"M-31 14Q-27 39 -45 72L-54 112Q-15 135 54 113L42 73Q33 52 30 14Z":
        knit?"M-23 5Q-36 15 -33 45Q-42 65 -50 82Q-54 91 -48 96Q-56 103 -51 108Q3 116 56 108Q61 103 53 96Q59 91 53 82L40 45Q39 15 25 5Z":
        "M-30 8Q-22 38 -46 69Q-55 94 -54 104Q0 118 57 104Q57 95 48 69Q35 46 33 8Z",
        grad(15,hem,knit?"#f7e8d5":shade,base,base,base),knit?"#755745":ink,knit?1.55:2.1);
      panel("M-23 37Q-26 59 -42 85Q-31 66 -23 70ZM30 41Q32 59 44 80L32 70Z",shade+"40",null);
      if(knit){
        for(const s of [-1,1])for(let i=0;i<4;i++){
          const [x,y]=point(3+s*(16+2*i),19+18*i);
          at(x,y,0,()=>line("M3 -1Q-7 5 -4 12M-2 -1Q8 5 5 12M3 8Q-7 14 -3 18M-2 8Q8 14 4 18","#d2bda6",1),s*faceWidth,1);
        }
        panel("M-42 92Q5 94 47 92M-28 62L-37 92M34 62L41 92M-6 40L-8 91M10 40L12 91",null,"#dbc5ac",.85);
        panel("M-7 85Q4 71 8 62Q4 78 -7 85Z","#dec7ae77",null);
        for(let i=-6;i<=6;i++){
          const x=3+i*8,y=106-Math.round(abs(i)*.38);
          line("M"+q(x,93)+"L"+q(x+i*.45,y+4),"#d7bda4",1.05);
        }
      }else{
        if(coat)fur(48,111,10,9);
        else panel("M-53 94Q-24 102 1 101Q5 98 5 16L10 16L10 102Q33 103 55 95L56 104Q28 110 10 110Q8 110 8 107Q6 111 2 111Q-21 111 -53 104Z",white,"#914359",1.4);
      }
    }
  }


  // The off-centre feet, bow heights and toe widths follow the seven
  // designs. Each entry contains two knee/ankle anchors and a toe radius.
  const tailoring={
    default:[[458,443,1352],[617,607,1352],15],
    jk:[[465,464,1356],[610,602,1356],16.5],
    maid:[[464,466,1360],[607,600,1360],16.5],
    winter:[[450,440,1354],[607,599,1354],19.8],
    home:[[444,429,1357],[620,616,1357],23.7],
    pajama:[[444,426,1356],[620,616,1356],23.7],
    holiday:[[453,459,1357],[599,596,1357],17.5]
  };

  // Define a drawing plane along a bone. Points are evaluated in the
  // character's coordinates so the knee, cuff and shoe can have different
  // tangents. No raster image or pre-drawn joint is transformed.
  function plane(x,y,a){
    const dx=cos(a),dy=sin(a);
    return (u,v)=>[x+dx*u-dy*v,y+dy*u+dx*v];
  }

  function slippers(q,p,bunny,width,toe,rise,view){
    const left=toe-width,right=toe+width;
    const face=toe+view*width*.51;
    const span=1-.46*abs(view);
    const fill=grad(q(0,-20)[1],q(0,13)[1],"#fffafa","#fff4f5","#f2e6ef");
    const dir=view<0?-1:1;
    const a=(u,v)=>q(toe+dir*u,v);
    path("M"+a(-width,3)+"C"+a(-width,-21)+" "+a(width*.67,-22+8*abs(view))+" "+a(width,-3)+
      "C"+a(width+4,10)+" "+a(width-4,14)+" "+a(0,14)+
      "Q"+a(-width,15)+" "+a(-width,3),fill,ink,2.15);
    line("M"+q(left+2,8)+"Q"+q(toe,18)+" "+q(right-2,8),"#c6aebf",1.25);
    if(p.back)return;
    for(const s of [dir,-dir]){
      const far=max(0,s*view);
      const root=face+s*width*.49*span-2*view;
      const ear=(u,v)=>q(root+s*u*(1-.43*far)+view*v*.12,v+3*far);
      const top=(bunny?-21:-19)-rise*2;
      if(bunny){
        path("M"+ear(-6,-10)+"C"+ear(-3,top-10)+" "+ear(13,top-8)+" "+ear(6,-7),white,ink,1.85);
        path("M"+ear(-3,-11)+"C"+ear(-1,top-2)+" "+ear(9,top-2)+" "+ear(4,-9),"#ffa3ad",null);
      }else{
        path("M"+ear(-7,-11)+"Q"+ear(1,top-3)+" "+ear(5,top)+"Q"+ear(9,-18)+" "+ear(7,-7),white,ink,1.85);
        path("M"+ear(-3,-11)+"Q"+ear(1,-17)+" "+ear(4,-18)+"L"+ear(4,-9),"#ff96aa",null);
      }
      const cheek=(u,v)=>q(face+s*width*u*span,v-rise);
      oval(...cheek(.33,-1),2.1-.8*far,2.15,ink);
      for(const v of [1,4])line("M"+cheek(.54,v)+"L"+cheek(.74,v+(v-2.5)*.47),"#f68e9f",1.35);
    }
    const m=(u,v)=>q(face+u*span,v-rise);
    line("M"+m(-4,2)+"Q"+m(-2,5)+" "+m(0,2)+"Q"+m(2,5)+" "+m(4,2),"#ae4054",1.24);
    oval(...m(0,.6),1.45*span,1,"#ff7d94");
  }

  function shoe(key,p,side,x,y,pitch,calf,raised){
    const winter=key==="winter", classic=key==="default", fest=key==="holiday";
    const slippersOn=key==="home" || key==="pajama";
    const turn=p.turn||0,profile=smooth((abs(turn)-.14)/.8);
    const view=Math.sign(turn)*profile,expose=raised*(1-profile*.8);
    // Extend only the toe. Keep the back of the sole under the shin.
    const neutral=tailoring[key][2]*(slippersOn?.9+.1*(p.stance??0):1);
    const toe=view*(slippersOn?6:8)*(1-.12*raised);
    const width=neutral+profile*((slippersOn?25:winter?24:22)-neutral);
    const q=plane(x,y,pitch);
    const right=toe+width, left=toe-width;
    const base=slippersOn?"#e4d7e4":winter?"#88523b":fest?"#832038":classic?"#312438":"#4d343e";
    const top=slippersOn?"#fffafa":winter?"#ce9064":fest?"#b32e46":classic?"#fffafd":key==="jk"?"#90645e":"#62424a";
    const bottom=18.4,edge=10-expose*5;
    path("M"+q(left+1,5)+"Q"+q(left-1,bottom)+" "+q(left+10,bottom)+
      "L"+q(right-11,bottom)+"Q"+q(right+1,bottom)+" "+q(right-1,5)+"Z",base,ink,2.15);
    if(slippersOn){
      slippers(q,p,key==="home",width,toe,expose,view);
      return;
    }
    if(winter){
      const shaft=plane(x,y,calf);
      path("M"+shaft(-16,-27)+"Q"+shaft(-17,-11)+" "+q(-16,4)+
        "Q"+q(0,11)+" "+q(17,3)+"Q"+shaft(17,-11)+" "+shaft(16,-27)+"Z","#ba7751",ink,2.15);
      curve(shaft,[[-16,-28,0],[-16,-36,-9,-32],[-5,-34,0,-31],[5,-34,9,-32],
        [16,-36,16,-28],[20,-23,16,-20],[14,-15,9,-17],[5,-14,0,-16],
        [-5,-14,-9,-17],[-15,-15,-16,-20],[-20,-23,-16,-28],[]],
        grad(y-34,y-15,white,"#fffbf9","#e7d9e3"),ink,1.8);
    }
    const opening=winter?-7:-13;
    const heel=classic?14:16;
    const lip=toe*1.28;
    const shoeSide=s=>{
      const forward=max(0,view*s);
      const edgeX=toe+s*width;
      return [q(s*(heel-2),opening+2),q(s*(heel+3+forward*4),opening+4+4*forward),
        q(edgeX+s*2,-1-forward*3),q(edgeX-s,edge-1)];
    };
    const [l0,l1,l2,l3]=shoeSide(-1),[r0,r1,r2,r3]=shoeSide(1);
    const maryJane=key==="maid"&&!p.back;
    const instep=(u,v)=>q(view*5+u*(1-.26*profile),v+u*view*.16);
    if(maryJane){
      path("M"+q(-13,-11)+"Q"+q(-12,9)+" "+instep(5,5)+"Q"+instep(13,4)+" "+instep(12,-10)+"Z","#fff8fa",null);
    }
    const openingPath=maryJane?
      "Q"+instep(-12,-9)+" "+instep(-11,-6)+"C"+instep(-10,5)+" "+instep(11,5)+" "+instep(11,-6)+"Q"+instep(12,-9)+" "+r0:
      "Q"+q(lip,opening-6)+" "+r0;
    path("M"+l0+openingPath+"C"+r1+" "+r2+" "+r3+"C"+q(right-3,edge+6)+" "+q(left+3,edge+6)+" "+l3+
      "C"+l2+" "+l1+" "+l0+"Z",grad(y-12,y+15,base,top,top),ink,2.15);
    line("M"+q(left+2,edge-2)+"Q"+q(toe,edge+6)+" "+q(right-2,edge-2),"#ffffff30",1.35);
    if(p.back){
      line("M"+q(left+2,edge-5)+"Q"+q(toe,edge+1)+" "+q(right-2,edge-5),base,1.6);
      return;
    }
    oval(...q(toe-4,5),3.6,1.7,"#fff8ee52");
    if(classic){
      for(const s of [-1,1]){
        const a=(u,v)=>q(lip*.55+s*u*(1-.24*view*s),v);
        path("M"+a(0,-10)+"Q"+a(9,-22)+" "+a(17,-20)+"Q"+a(15,-8)+" "+a(4,-6)+"Z","#389b94",ink,1.6);
        path("M"+a(0,-9)+"Q"+a(4,-14)+" "+a(8,-14)+"L"+a(5,-7)+"Z",white,null);
        path("M"+a(0,-6)+"Q"+a(15,-12)+" "+a(17,-1)+"L"+a(14,-3)+"L"+a(15,3)+"Z",honey,ink,1.3);
        path("M"+a(0,-6)+"Q"+a(11,-12)+" "+a(13,4)+"Q"+a(5,3)+" "+a(0,-6),"#382536",ink,1.1);
        line("M"+a(2,-4)+"Q"+a(7,4)+" "+a(12,4),honey,1.4);
      }
      path("M"+instep(0,-4)+"L"+instep(-5,3)+"L"+instep(0,6)+"L"+instep(5,3)+"Z","#95c5b3",ink,1.1);
      gem(...instep(0,-5),2.7);
    }else if(key==="maid"){
      path("M"+q(-14,-7)+"Q"+instep(0,-17)+" "+q(14,-7)+"L"+q(13,-3)+
        "Q"+instep(0,-11)+" "+q(-13,-3)+"Z","#65454d",ink,1.5);
      line("M"+instep(-7,-10)+"Q"+instep(-3,-11)+" "+instep(1,-10),"#987079",1);
      gem(...q(13*side,-6),3.05);
    }else if(key==="jk"){
      path("M"+instep(-11,-5)+"Q"+instep(0,-18)+" "+instep(11,-5)+"Z","#ab7970",ink,1.4);
      path("M"+instep(-12,-4)+"Q"+instep(0,-10)+" "+instep(12,-4)+"L"+instep(12,2)+
        "Q"+instep(0,-2)+" "+instep(-12,2)+"Z","#875c56",ink,1.5);
      line("M"+instep(-6,-2)+"Q"+instep(0,-4)+" "+instep(6,-2),"#482c32",1.5);
      line("M"+instep(-7,-5)+"L"+instep(-3,-6),"#d39f91",1.2);
    }else {
      const v=winter?-11:-6, trim=winter?"#ffe6b9":"#487556";
      for(const s of [-1,1]){
        const a=(u,z)=>q(lip+s*u*(winter?.83:1)*(1-.32*view*s),v+z);
        const seam=winter?"#78432b":ink;
        curve(a,[[1,0,0],[8,10,12,8],[13,7,5,0],[]],trim,seam,1.3);
        curve(a,[[1,0,0],[17,-13,17,8,1,2],[]],trim,seam,1.35);
        line("M"+a(4,0)+"Q"+a(10,-2)+" "+a(9,0),winter?"#a36141":"#91b681",1.4);
      }
      oval(...q(lip,v),winter?2.2:3,winter?2.4:3.3,trim,winter?"#986343":ink,1.2);
    }
  }
  function leg(key,p,side){
    const [knee,ky,ankle,sole,tilt=0]=side<0?p.leftLeg:p.rightLeg;
    const rest=p.stance??0, sit=p.sit??0;
    const [u,v,h]=tailoring[key][side<0?0:1];
    const pj=key==="pajama", pants=pj||key==="home", dark=key==="default";
    const winter=key==="winter", short=key==="jk";
    const hipX=pants?side*20+rest*(u-543-72*side)*.05:
      side*18+rest*(u-543-66*side)*.14;
    const hipY=91;
    // The front-view leg solver folds sideways when the body sinks. Project
    // that bend into depth, easing back to the full stride in profile.
    const profile=min(1,abs(p.turn||0));
    const front=(1-smooth((profile-.25)/.28))*(1-smooth((sit-.3)/.32));
    const spread=pants?front*max(0,23-(p.rightLeg[2]-p.leftLeg[2])*.5)*(1-rest):0;
    const x=ankle+((v-543)*.28-20*side)*rest+side*spread;
    const y=sole+((h-685)*.28-189)*rest;
    const axis=hipX+(x-hipX)*saturate((ky-hipY)/max(1,y-hipY));
    const target=knee+((u-543)*.28-19*side)*rest;
    const offset=(target-axis)*side;
    const tucked=max(pants?-.6:-2,min(1.1,offset));
    const kx=target+side*front*(tucked-offset);
    const shin=atan2(kx-x,y-ky);
    const thigh=atan2(hipX-kx,ky-hipY);
    const length=max(1,hypot(kx-x,ky-y));
    const bend=(1-cos(shin-thigh))*.5;
    const ground=256+p.y+x*sin(p.roll)+y*cos(p.roll);
    const rise=min(1,max(0,(444-ground)/45));
    const bunch=min(1,bend+.58*rise+.2*sit);
    const width=(pants?18:dark?13.2:winter?14:13.6)*(1-.14*profile);
    const cuff=(pants?15:dark?10.5:11)*(1-.1*profile);
    const calf=plane(kx,ky,shin), upper=plane(kx,ky,thigh);
    const kneeShade=pj?"#dd7d94":pants?"#889883":dark?"#332a48":"#ccbecf";
    const [lit,shadow]=pj?["#ffacbd","#DF7E96"]:pants?["#b5c4ac","#819079"]:
      dark?["#47687b","#332c4b"]:winter?["#fffbf6","#ecdbd5"]:["#fff9fd","#ddd0df"];
    // An overlapping thigh and calf share a continuous outer contour.
    // Draw both ink passes first so no joint seam appears on a deep bend.
    const upperLength=hypot(kx-hipX,ky-hipY)*(1-min(1,sit*1.6));
    const hipWidth=width+(pants?-1.5:1.5);
    const thighWidth=width+(pants?-.5:.5);
    const hipRound=(pants?5:9)*smooth((p.seat||sit)*2);
    const thighShape="M"+upper(-hipWidth,-upperLength+hipRound)+
      "Q"+upper(-thighWidth,-upperLength*.45)+" "+upper(-width,0)+
      "C"+upper(-width,width*1.28)+" "+upper(width,width*1.28)+" "+upper(width,0)+
      "Q"+upper(thighWidth,-upperLength*.45)+" "+upper(hipWidth,-upperLength+hipRound)+
      "C"+upper(hipWidth,-upperLength-hipRound*.55)+" "+upper(-hipWidth,-upperLength-hipRound*.55)+" "+upper(-hipWidth,-upperLength+hipRound)+"Z";
    const end=max(1,length-(winter?16:pants?18:4));
    const drape=width+5+bunch*2;
    const round=width*1.32;
    const calfShape="M"+calf(-width,0)+"C"+calf(-width,-round)+" "+calf(width,-round)+" "+calf(width,0)+
      (pants?
      "C"+calf(width+1,end*.28)+" "+calf(drape+5*side,end*.58)+" "+calf(cuff+2,end)+
      "Q"+calf(0,end+7)+" "+calf(-cuff-2,end)+
      "C"+calf(-drape+5*side,end*.63)+" "+calf(-width-1,end*.26)+" "+calf(-width,0)+"Z":
      "C"+calf(width,end*.34)+" "+calf(cuff+1,end*.68)+" "+calf(cuff,end)+
      "Q"+calf(0,end+9)+" "+calf(-cuff,end)+
      "C"+calf(-cuff-1,end*.68)+" "+calf(-width,end*.34)+" "+calf(-width,0)+"Z");
    const thighVisible=upperLength>1;
    const fabric=pants?grad(ky-upperLength,ky+length,shadow,lit,lit):
      grad(ky-width,ky+length,shadow,lit,dark?shadow:"#fdf5f7");
    if(thighVisible)line(thighShape,ink,4.2);
    line(calfShape,ink,4.2);
    if(thighVisible){
      path(thighShape,short||dark&&!p.back ? grad(ky-23,ky+2,"#e6a996",skin,skin) : fabric,null);
      if(pants){
        const drift=side*(3+5*bunch);
        c.save();c.clip(new Path2D(thighShape));
        path("M"+upper(-width,-upperLength)+"L"+upper(width,-upperLength)+
          "L"+upper(width-1,-upperLength*.45)+"Q"+upper(drift,-upperLength*.68)+" "+
          upper(-width+2,-upperLength*.51)+"Z",kneeShade,null);
        c.restore();
      }
    }
    c.save();
    c.clip(path(calfShape,fabric,null));
    if(pants){
      // Relaxed trousers drape at the ankle. With a flexed knee the long
      // diagonal crease breaks into a short gathering on the inside.
      const s=side;
      const a=(u,v)=>calf(s*u,v);
      const ridge=end*(.76-.22*bunch);
      if(s<0){
        curve(a,[[-width,-10,0],[-4,ridge+2,11,ridge-7],
          [-3,ridge+12,-width,0]],kneeShade,null);
      }else{
        curve(a,[[-width,end,0],[-8,ridge,11,ridge-8],
          [1,end+3,-14,end-3]],kneeShade,null);
      }
      curve(a,[[width+1,1,0],[13,-4,8,-15],[10,-3,width+1,5]],kneeShade,null);
      curve(a,[[-21,end-10,0],[-14,end+1,3,end-3],[14,end,16,end-10],
        [20,end,16,end+5],[-19,end+6]],shadow,null);
    }else{
      path("M"+calf(-width,0)+"Q"+calf(-width+1,end*.44)+" "+calf(-cuff,end)+
        "Q"+calf(-width+2,end*.5)+" "+calf(-width+3,0),dark?"#fff1":"#cdbdd05c",null);
      if(short||(dark&&!p.back)){
        const start=short?4-4*sit:-9+6*sit;
        const a=(u,v)=>calf(u,v+start);
        path("M"+a(-21,-27)+"L"+a(21,-27)+"L"+a(21,0)+
          "Q"+a(0,6)+" "+a(-21,0)+"Z",skin,null);
        if(short){
          line("M"+a(-18,0)+"Q"+a(0,6)+" "+a(18,0),"#644755",1.5);
          line("M"+a(-18,5)+"Q"+a(0,11)+" "+a(18,5),"#d2c3d3",1.6);
        }else if(!p.back){
          for(const s of [-1,1]){
            curve(a,[[0,1,0],[5*s,-5,14*s,-6],[14*s,0],[6*s,1,0,8],[]],white,"#554254",.95);
            curve(a,[[0,1,0],[6*s,-3,10*s,-4],[3*s,0,0,6]],"#cbc4d3",null);
            const rim="M"+a(14*s,-2)+"Q"+a(9*s,-2)+" "+a(3*s,5)+
              "C"+a(10*s,10)+" "+a(2*s,10)+" "+a(0,15);
            line(rim,"#503625",3.6);line(rim,"#e6c992",2);
          }
          curve(a,[[0,4,0],[-4,8,0,12],[4,8,0,4]],white,"#755237",1.1);
          curve(a,[[0,12,0],[2,14],[0,17],[-2,14],[]],"#edc77e","#563c2d",1);
        }
      }
    }
    c.restore();
    if(pants){
      const ankle=plane(x,y,shin);
      path("M"+ankle(-cuff,-19)+"Q"+ankle(0,-22)+" "+ankle(cuff,-19)+
        "L"+ankle(cuff-2,-5)+"Q"+ankle(0,0)+" "+ankle(2-cuff,-5)+"Z",lit,ink,1.55);
      for(let i=-2;i<=2;i++)line("M"+ankle(i*5,-19)+"L"+ankle(i*4,-7),kneeShade,pj?1:1.45);
    }
    // A boot shaft follows the shin, but its sole settles flat at contact.
    const bootPitch=shin+max(-.2,min(.2,tilt-shin));
    const pitch=winter?tilt+(bootPitch-tilt)*min(1,rise*3):tilt;
    // Keep the outer corner of a rolled slipper above the ground.
    const angle=pitch+p.roll;
    const toeDrop=abs(sin(angle))*(pants?17:14)+19*cos(angle)+p.turn*sin(angle)*8;
    const contact=max(0,ground+toeDrop-465)/cos(p.roll);
    shoe(key,p,side,x,y-contact,pitch,shin,rise);
  }

  const saturate=v=>max(0,min(1,v));
  const smooth=v=>saturate(v)**2*(3-2*saturate(v));
  function limbFrame(x,y,dx,dy){
    const len=max(.01,hypot(dx,dy)), u=dx/len, v=dy/len;
    return (offset,along)=>[x+offset*v+along*u, y-offset*u+along*v];
  }

  // Paths are built at their final coordinates. Control points measured
  // along a limb follow its joint positions, natural width and foreshortening.
  function curve(frame,commands,fill,stroke=ink,w=2.2,target=new Path2D()){
    const point=(cmd,i)=>frame(cmd[i],cmd[i+1]);
    for(const cmd of commands){
      switch(cmd.length){
        case 0:target.closePath();break;
        case 2:target.lineTo(...point(cmd,0));break;
        case 3:target.moveTo(...point(cmd,0));break;
        case 4:target.quadraticCurveTo(...point(cmd,0),...point(cmd,2));break;
        case 6:target.bezierCurveTo(...point(cmd,0),...point(cmd,2),...point(cmd,4));break;
      }
    }
    if(fill){c.fillStyle=fill;c.fill(target)}
    if(stroke){c.strokeStyle=stroke;c.lineWidth=w;c.stroke(target)}
    return target;
  }

  // Ease the hands apart when they meet at the centre of the chest. A held
  // object or a deliberate crossing of the arms has its own contact points.
  function wristX(p,side){
    const x=side<0?p.leftArm[0]:p.rightArm[0];
    const span=p.rightArm[0]-p.leftArm[0],height=abs(p.leftArm[1]-p.rightArm[1]);
    const together=smooth((span-5)/16)*smooth((34-height)/20)*(1-(p.weight||0));
    const eased=x+side*max(0,35-span)*.5*together;
    return eased;
  }

  const garmentYaw=p=>max(-1,min(1,p.bodyYaw??p.turn??0));
  function armGeometry(key,p,side){
    const [,targetY,pose="relax",,prior=pose,progress=1]=side<0?p.leftArm:p.rightArm;
    const [vx,vy]=(side<0?p.leftVelocity:p.rightVelocity)||[0,0];
    const dxLag=Math.tanh(vx*side/250),dyLag=Math.tanh(vy/240);
    const lift=smooth((75-targetY)/108);
    const yaw=side*garmentYaw(p);
    // Work in mirrored shoulder space, with positive X always outwards.
    // The near sleeve follows the turning armhole under the collar.
    const socketWidth=key==="home"?22:key==="maid"?26:24;
    const collar=key==="holiday"||key==="winter"?29:key==="pajama"?28:24;
    const sx=socketWidth*cos(.58*yaw)+9*sin(yaw)+1.5*lift;
    const sy=collar-3*lift-1.5*yaw-.7*dyLag-9*(p.ledge||0);
    const targetX=wristX(p,side)*side;
    const mix=smooth(progress);
    const relaxed=(prior==="relax"?1-mix:0)+(pose==="relax"?mix:0);
    const hang=relaxed*smooth((targetY-54)/24)*smooth((targetX-28)/22)*
      (1-(p.weight||0))*(1-(p.ledge||0))*(1-(p.peek||0));
    const tx=targetX-sx,ty=targetY-sy;
    const L1=33,L2=33,limit=L1+L2,extension=6;
    const raw=hypot(tx,ty);
    const reach=raw<=limit?raw:limit+extension*Math.tanh((raw-limit)/extension);
    const ratio=raw?reach/raw:1;
    const dx=tx*ratio,dy=ty*ratio,reachX=sx+dx,y=sy+dy;

    // Close grips come forward. As the hand rises to the chin it moves
    // back toward the face, keeping the forearm visible over the collar.
    const toFace=smooth((-dy-6)/20)*(1-smooth((reach-38)/20));
    const dz=26*(1-smooth((reach-6)/30))+4*(1-smooth(reach/(limit*.8)))-22*toFace;
    const dist=hypot(dx,dy,dz);
    const along=(L1*L1-L2*L2+dist*dist)/(2*dist);
    const h=Math.sqrt(max(0,L1*L1-along*along));
    const nx=dx/dist,ny=dy/dist,nz=dz/dist;
    // Fold back in depth, leading down a little more across the chest.
    // Ease the visible bend to zero before either bone starts stretching.
    const cross=smooth(-dx/23),flex=1-smooth((dist-49)/14);
    const px=(.42-.15*cross)*flex,py=(.55+.4*cross)*flex,pz=-1.3;
    const dot=px*nx+py*ny+pz*nz;
    const ux=px-dot*nx,uy=py-dot*ny,uz=pz-dot*nz;
    // Near the shoulder the wrist ray can align with the pole and flip
    // the elbow. Ease into a downward fold within both projected bones.
    const projected=smooth((reach-20)/16);
    const scale=h*projected/max(.5,hypot(ux,uy,uz));
    const tuck=max(0,L1-reach*.5)*(1-projected);
    let ex=sx+nx*along+ux*scale+px*tuck;
    const drop=ny*along+uy*scale+.88*tuck;
    // Round the transition into the six-pixel minimum over a two-pixel band.
    const lowered=drop<5?6:drop+.25*max(0,7-drop)**2;
    let ey=sy+drop+smooth(dy/12)*(lowered-drop);
    // Keep the pen tip on its mark as the writing arm clears the pad.
    if(side>0 && (p.prop==="write"||p.prop==="draw")){
      const weight=smooth(p.weight);
      const edgeX=54;
      const edgeY=-17;
      const ca=cos(p.propAngle),sa=sin(p.propAngle);
      ex+=weight*(p.propX+edgeX*ca-edgeY*sa-ex);
      ey+=weight*(p.propY+edgeX*sa+edgeY*ca-ey);
    }
    const a=hypot(ex-sx,ey-sy),b=hypot(reachX-ex,y-ey);
    const bend=h/L1,fold=smooth(1-(dist/limit)**2);
    const drift=2.6*(dyLag*(reachX-ex)-dxLag*(y-ey))/max(1,b);
    const breeze=(drift+.7*sin((p.time||0)*3.7+side*.68)*(.38+lift))*smooth(b/22);
    const cuffAngle=atan2(reachX-ex+breeze,y-ey-.4*dyLag)+.075*hang;
    // The neutral track marks the cuff band. Extend its hem along the
    // straight sleeve without moving the IK target or any prop contact.
    const cuff=limbFrame(reachX,y,sin(cuffAngle),cos(cuffAngle));
    const hem=12*hang;
    const [palmX,palmY]=cuff(0,hem);
    return {
      a,b,bend,fold,breeze,dyLag,sx,sy,y,reachX,side,
      hang,hem,cuffAngle,palmX,palmY,
      upper:limbFrame(sx,sy,ex-sx,ey-sy),
      fore:limbFrame(ex,ey,reachX-ex,y-ey),
      cuff:(u,v)=>cuff(u,v+hem)
    };
  }

  function trimSleeve(key,shape) {
    const {cuff,b,breeze,fold,dyLag}=shape;
    const d=(key==="maid"?14:key==="jk"||key==="home"?13:key==="default"?15:16)+.65*dyLag, edge=1;
    const w=(key==="winter"?14:key==="home"||key==="pajama"?13:key==="jk"?11.5:12)+.4*fold;
    const arc=4+fold*2+breeze*.24;
    const snow=grad(shape.y-19,shape.y+8,white,"#fffafc","#e6d8e6");
    const knit=key==="home",uniform=key==="jk",maid=key==="maid",classic=key==="default";
    const fur=key==="winter"||key==="holiday";
    // Project a continuous hem from a broad band to an end-on opening.
    // The elbow can pass straight behind the wrist while the rim stays round.
    const front=1-smooth((b-10)/17),side=1-front;
    const radius=w+(fur?2:.6);
    const top=-d*side-(.27*b+.71*radius)*front;
    const bottom=-edge*side+(.71*radius-.27*b)*front;
    const half=.71*radius*front,reach=radius*1.41*front;
    const neck=half+(classic||maid?11:w)*side;
    const hem=half+(classic?15:maid?14:w)*side;
    const edgeX=reach+(fur?w+4:classic||maid?14:w+.8)*side;
    const scallop=(points,from,to,baseline,delta,bulge)=>{
      const count=4;
      const slope=i=>2*i/count-1,depth=i=>baseline+delta*(1-slope(i)**2);
      for(let i=0;i<count;i++){
        const x=(i+.5)/count;
        points.push([from+x*(to-from),depth(i+.5)+bulge,from+((i+1)/count)*(to-from),depth(i+1)]);
      }
    };
    const rim=[[-neck,top,0]];
    if(fur){
      scallop(rim,-neck,neck,top,arc*.35*side-.29*radius*front,-(5+fold)*side);
    }else rim.push([breeze,(arc-d)*side-(radius*1.41+.27*b)*front,neck,top-breeze*.55]);
    rim.push([edgeX,(top+bottom)*.5,hem,bottom]);
    if(fur||classic||maid){
      scallop(rim,hem,-hem,bottom,2*side+.29*radius*front,(fur?4:6)*side);
    }else rim.push([0,bottom+5*side+half,-hem,bottom]);
    rim.push([-edgeX,(top+bottom)*.5,-neck,top],[]);
    const band=curve(cuff,rim,uniform?"#3c394f":knit?ivory:snow);
    c.save();c.clip(band);
    if(front>0){
      const [cx,cy]=cuff(0,-.27*b);
      c.save();c.globalAlpha*=front;
      oval(cx,cy,radius-4,radius-4,uniform?"#272339":knit?"#eddbc3":"#ded1df",uniform?white:fine,1.1);
      c.restore();
    }
    c.globalAlpha*=side;
    curve(cuff,[[-w,top,0],[-w+6,top],[-w+10,bottom+2],[-w-4,bottom]],uniform?"#272339":knit?"#eddbc3":"#dfcfdc",null);
    const stripe=(height,color,lw)=>curve(cuff,[[-w,height,0],[breeze,height+arc,w,height-breeze*.55]],null,color,lw);
    if(knit){
      for(let j=-2;j<=2;j++){
        const x=j*6,curveY=2-.23*j*j;
        curve(cuff,[[x,top+curveY+1,0],[x+breeze*.4,bottom+curveY-1]],null,"#d7bba3",1.45);
      }
    }else if(uniform||key==="pajama"){
      stripe(top+(d-edge)*.32,uniform?white:"#cab2c4",1.6);
      if(uniform)stripe(top+(d-edge)*.7,white,1.7);
    }else if(classic||maid){
      curve(cuff,[[-13,top,0],[-7,bottom+2],[-7,top+2],[10,top,0],[8,bottom+2],[13,top+2]],"#d5c6dd",null);
      if(classic)stripe(top+1,"#46445c",3.3);
    }else{
      const lining=[[-hem,bottom-4,0]];
      scallop(lining,-hem,hem,bottom-4,2,4);
      lining.push([hem,12],[-hem,12],[]);
      curve(cuff,lining,"#e6d6df",null);
    }
    c.restore();
    if(classic||maid){
      c.save();c.globalAlpha*=side;
      if(classic){
        curve(cuff,[[9,top,0],[1,top+1,-5,top-9],[5,top-10,9,top],
          [9,top-8,17,top-13],[21,top-4,9,top]],white,fine,1.4);
        if(shape.side>0)gem(...cuff(10,top),3.5);
      }else{
        curve(cuff,[[-15,top-5,0],[-22,top-3,-14,top+4],[-6,top+8,-4,top+5],
          [4,top+9,9,top+5],[16,top+6,18,top+1],[17,top-7,11,top-4],
          [0,top,-15,top-5]],snow);
        for(let j=-1;j<=1;j++)curve(cuff,[[j*9,top,0],[j*11+breeze,top+4]],null,"#c8b9cf",1.7);
      }
      c.restore();
    }
  }
  function upperArm(key,p,side){
    const geometry=armGeometry(key,p,side);
    const {upper,fore,a,b,sy,y,breeze,bend,fold,hem}=geometry;
    const pj=key==="pajama",winter=key==="winter",knit=key==="home";
    const maid=key==="maid",uniform=key==="jk",holiday=key==="holiday";
    const [lit,shade]=colors[key];
    const width=winter?11.6:knit||pj?11:holiday?9.8:10;
    const cap=width+(maid?1.5:0);
    const overlap=7+fold;
    const r=width+.5*fold;
    const elbow=width+.9*fold+.5;
    const swell=winter||knit||pj?3.6:2.6;
    const end=b+hem-min(10,b*.27);
    const cloth=grad(min(sy,y)-8,max(sy,y)+10,lit,lit,pj?"#ffaabd":lit);
    const body=[
      [-cap,1,0],[-cap,-13,cap,-13,cap,1],
      [cap,a*.22,cap+.3*breeze,a*.54,r,a*.76],
      [r+1,a*.82,elbow-1,a-2,elbow-2,a+1],
      [r-4,a+6,-r+2,a+6,-r+1,a+1],
      [-r-1,a-3,-width+breeze*.5,a*.75,-cap,a*.45],
      [-cap,a*.13,-cap,1],[]
    ];
    const under=[
      [-r,-4,0],[-r*.7,-overlap,elbow*.82,-overlap,elbow,-3],
      [elbow+.5,b*.02,elbow+.5,b*.11],
      [elbow+swell+breeze,end*.43,r+swell,end*.64,r+1,end*.82],
      [r+.5,end*.94,r-1,end],[1,end+4,-r+1,end],
      [-r-swell*.3,end*.7,-r+breeze,end*.48,-r-.5,b*.22],
      [-r-1,b*.13,-r,-4],[]
    ];
    c.save();
    if(side<0)c.scale(-1,1);
    c.lineJoin="round";
    // The collar and side seam cover the rounded sleeve cap. The forearm
    // can cross the chest without moving the shoulder in front of it.
    const outline=curve(upper,body,cloth,ink,3.6);
    c.clip(outline);
    curve(upper,[[-r,-3,0],[-5,a*.22,-8,a*.52,-r,a*.78],[-r-3,0]],shade,null);
    curve(upper,[[r,a*.78,0],[8,a*.79,1,a*.6],[7,a*.89,r+2,a*.86]],shade,null);
    if(winter||uniform)curve(upper,[[r,a*.33,0],[2,a*.61],[r,a*.44]],shade,null);
    if(maid){
      curve(upper,[[-18,a*.45,0],[-6,a*.69,1,a*.49],[6,a*.65,18,a*.46],[r,a*.74],[-r,a*.62]],shade,null);
      curve(upper,[[-13,a*.59,0],[0,a*.7,13,a*.6]],null,"#3c2736",1.2);
    }
    if(knit){
      for(let i=0;i<2;i++){
        const t=i*a*.43;
        curve(upper,[[4,t,0],[-7,t+a*.25,-2,t+a*.45],[-3,t,0],[7,t+a*.21,3,t+a*.43]],null,"#dcc6b1",1.2);
      }
    }
    if(key==="default"||(holiday&&p.back)){
      const l=holiday?min(20,a*.65):min(47,a+6);
      const w=holiday?14:18;
      curve(upper,[[-12,-4,0],[-3,-10,11,-2],[12,l*.37,w+breeze,l],
        ...(holiday?[[w-4,l+6,7,l+4],[0,l+10,-15,l-2]]:[[0,l-8,-15,l-2]]),
        [-14,l*.3,-12,-4],[]],holiday?"#ad3445":grad(0,55,"#523946","#362032"),null);
      curve(upper,holiday?[[-13,l-4,0],[0,l+7,7,l+1],[w-5,l+3,w+breeze-1,l-2]]:
        [[-13,l-4,0],[0,l-11,w+breeze-1,l-2]],null,honey,2.3);
      if(!holiday){
        // The gold braid and mint drop belong to the moving cape sleeve.
        const trim=(u,v)=>upper(u,v*l/47);
        curve(trim,[[-11,2,0],[-3,12,11,10],[4,10,0],[5,18,10,23],
          [-10,8,0],[-4,17,6,20]],null,"#dabe87",2.25);
        curve(trim,[[6,17,0],[13,18,11,24],[5,24,6,17]],"#599797","#ebd19e",1.35);
        curve(trim,[[8,41,0],[w+breeze-1,45],[w-2,50],[8,41]],"#327e82",ink,1.55);
      }
    }
    c.restore();
    return function forearm(){
      c.save();
      if(side<0)c.scale(-1,1);
      const sleeve=curve(fore,under,null,null);
      // A folded elbow needs an outline where it crosses the collar.
      // Leave only a soft crease at the joint of a straight sleeve.
      const [ex,ey]=fore(0,0);
      const dot=(ex-geometry.sx)*(geometry.reachX-ex)+(ey-sy)*(y-ey);
      const crease=smooth(.8-dot/max(1,a*b));
      c.lineWidth=3.8;c.strokeStyle=ink;
      c.save();
      const outside=new Path2D();
      outside.rect(-160,-160,320,320);
      outside.addPath(outline);
      c.clip(outside,"evenodd");
      c.stroke(sleeve);
      c.restore();
      c.save();
      c.globalAlpha*=.12+.88*crease;
      c.stroke(sleeve);
      c.restore();
      c.fillStyle=cloth;c.fill(sleeve);
      c.save();c.clip(sleeve);
      curve(fore,[[-r,1,0],[-r+3,b*.31,2+breeze,b*.53],[-7,b*.5,-8,end],[-r-4,end]],shade,null);
      curve(fore,[[elbow+1,0,0],[10,4+3*bend,4,2],[10,9,elbow+5,8]],shade,null);
      if(knit)curve(fore,[[4,-4,0],[3,b*.25,-2,b*.23],[-7,b*.4,-3,b*.62],[1,b*.16,0],[8,b*.26,5,b*.58]],null,"#dbc4ad",1.4);
      c.restore();
      trimSleeve(key,geometry);
      c.restore();
    };
  }

  // Four fingertip heights, thumb opening, lower palm, curl and paw pads.
  // Shared web points keep the hand a single silhouette during transitions.
  const fingers={
    relax:[0,0,0,0,0,1,0,0], type:[0,0,0,0,.1,.65,.08,0],
    grip:[.12,.08,.05,0,0,.12,.83,0], hold:[.12,.1,.06,0,.1,.1,.7,0],
    wrap:[.4,.55,.47,.21,0,.04,0,0],
    fist:[0,0,0,0,0,.1,1,0], rub:[.15,.16,.1,0,0,.08,.45,0],
    point:[1,0,0,0,0,.08,.93,0], peace:[.96,1,0,0,0,.08,.92,0],
    open:[.68,.8,.69,.46,1,.07,0,0], comb:[.51,.63,.53,.34,.52,.08,0,0],
    paw:[.32,.4,.36,.24,.17,.1,0,1]
  };
  function hand(key,p,side){
    const [,,shape="relax",tilt=0,prior=shape,progress=1]=side<0?p.leftArm:p.rightArm;
    const {palmX,palmY:y,fore,b,hang,cuffAngle}=armGeometry(key,p,side);
    const x=side*palmX;
    const [vx]=(side<0?p.leftVelocity:p.rightVelocity)||[0];
    const now=fingers[shape]||fingers.relax,old=fingers[prior]||now;
    const mix=smooth(progress);
    const grip=now.map((v,i)=>old[i]+(v-old[i])*mix);
    const pose=name=>(prior===name?1-mix:0)+(shape===name?mix:0);
    const [,,,,thumb,rest,curl,paw]=grip;
    const peace=pose("peace"),point=pose("point"),typing=pose("type"),wrap=pose("wrap");
    const hold=pose("hold"),fist=pose("fist")*(1-(p.weight||0));
    const [ex,ey]=fore(0,0);
    const axis=atan2(x-side*ex,ey-y);
    const lag=-.11*Math.tanh(vx/275)*(1-(p.weight||0));
    const tuck=(pose("fist")+pose("grip"))*smooth((y-38)/24)*smooth(b/12)*(1-(p.weight||0));
    const cuffDelta=-side*cuffAngle-tilt;
    const authored=tilt+lag+(pose("open")+pose("comb"))*.26*sin(axis-tilt)
      +hang*atan2(sin(cuffDelta),cos(cuffDelta))+.32*tuck*sin(cuffDelta);
    // Follow the sleeve out of the cuff. At a foreshortened elbow the
    // projected forearm can reverse, so retain the authored wrist there.
    const extend=fist*smooth(b/18);
    const lowered=extend*smooth((y-42)/28)*smooth((-cos(axis)+.08)/.78);
    const lifted=atan2(sin(axis),max(.24,cos(axis)));
    const angle=authored+.80*(extend-lowered)*(lifted-authored);
    const cx=x+4.5*extend*sin(axis),cy=y-4.5*extend*cos(axis);
    const palmWidth=1+(key==="winter"?0:.1*hang);
    const loc=(u,v)=>[cx+side*u*palmWidth*cos(angle)-v*sin(angle),cy+side*u*palmWidth*sin(angle)+v*cos(angle)];
    const base=8+8*rest+hang;
    if(key==="winter"){
      // A mitten has one uninterrupted crown, even for a pointing gesture.
      const tip=-10-4*max(...grip.slice(0,4))+6*rest;
      const bulge=13+1.7*thumb;
      curve(loc,[[-10,1,0],[-11,tip+3,-7,tip,0,tip],
        [9,tip,12,tip+5,12,base-8],[12,base+3,-4,base+4,-7,base-1],
        [-bulge,base+1,-bulge-2,base-8,-10,1],[]],
        grad(y-12,y+16,"#a6b2de","#8e9bc9","#7884b5"),ink,2.15);
      curve(loc,[[-7,base-1,0],[-9,base-4,-7,base-7],[-6,base-4,-4,base]],"#727fb1",null);
      curve(loc,[[4,tip+3,0],[8,tip+4,9,tip+8]],null,"#c4cef0",1.65);
      return;
    }
    // Turn the knuckles down into a back-of-hand view as the fist drops.
    // The palm disappears behind the thumb without rotating through 180°.
    const palm=[[-9,1,0]];
    // Short round lobes share their bases. Only the two V-sign fingertips
    // separate, leaving the other knuckles tucked under the thumb.
    const web=[-9,-4.3+1.5*peace,.5+2.5*peace,5.4+peace,10];
    const tips=[-6.6+2*point-1.7*peace,-1.9+5.6*peace,3+1.7*peace,7.4+.5*peace];
    const root=-5+3*rest+2.8*hang-1.6*fist+1.8*lowered,down=pose("relax")+typing+lowered;
    palm.push([-9.8,root+2,web[0],root]);
    for(let i=0;i<4;i++){
      const e=grip[i],v=root-1.5-7*e-3*e*(point+peace)+.6*abs(i-1.3);
      const u=tips[i],r=2.3+.43*e+.55*fist;
      const join=root-1.85*min(e,grip[i+1]||0)-fist*(i===1?1:.6);
      const wrist=t=>t+down*(root-1.4*(1-(u/10)**2)-t);
      palm.push([u-r,wrist(v+.6),u-r*.52,wrist(v-1),u,wrist(v-1)],
        [u+r*.65,wrist(v-1),u+r,wrist(v+.6),web[i+1],wrist(join)]);
    }
    const rounded=fist+peace+point+wrap-lowered;
    palm.push([12,base-6,10.4,base-2*rounded,6.5,base],
      [5,base+3-2*rounded,1,base+2.8-1.8*rounded,-.5,base+.5+rounded],
      [-3,base+2-rounded+4*typing,-7,base+1-rounded+5*typing,-8,base-2+hang],
      [-12-2*thumb+3*wrap,base-2,-14-2*thumb+5*wrap,2-6*thumb,-9,1],[]);
    const fill=grad(y-11,y+15,"#fff3ed","#ffede5","#ffdac9");
    curve(loc,palm,fill,ink,2.15);
    if(rounded<1){
      c.save();c.globalAlpha*=1-rounded;
      curve(loc,[[-.5,base+.5,0],[-1.6,base-1,-.7,base-3],[6.5,base,0],[7.2,base-1,6,base-2.6]],null,"#e8a58d",1);
      c.restore();
    }
    if(thumb>0)curve(loc,[[-9,1,0],[-8,2,-7,3]],null,"#e6a085",thumb*1.2);
    if(curl>lowered){
      c.save();c.globalAlpha*=curl-lowered;
      const pinch=hold+pose("grip");
      // Curled fingertips tuck behind the thumb. The thumb has an open
      // crease at the base instead of a second outline around the palm.
      curve(loc,[[3,-6,0],[2.7,-3,3,-1],[7,-5,0],[6,-3,6,0]],null,"#d88f81",1);
      curve(loc,[[-9,base-2,0],[-13,2,-11,-3-2*pinch,-7,-3-pinch],
        [-3,-3,1,-1,1,1],[.6,4,-2,4,-5,3]],"#fff2ea","#865046",1.25);
      c.restore();
    }
    if(paw){
      c.save();c.globalAlpha*=paw;
      curve(loc,[[-6,4,0],[-5,1,-2,1,-2,-1],[0,-3,2,-1],[2,1,6,1,6,4],
        [6,7,3,7,0,5],[-3,7,-6,7,-6,4]],"#f5989f",null);
      for(let j=0;j<4;j++)oval(...loc(tips[j],j===1||j===2?-5:-4),1.6,1.9,"#f5989f",null,0,angle);
      c.restore();
    }
  }

  return {torso,trousers,leg,upperArm,hand};
};

