"use strict";

// Pixi and hit testing share the completed frame while the next one is drawn.
window.createChibi = async function () {
  const suits=Object.keys(await window.loadChibiReferences());
  const root=new PIXI.Container();
  root.visible=false;
  const width=560,height=468,neck=256;
  function createSlot(density){
    const canvas=document.createElement("canvas");
    canvas.width=density*width;
    canvas.height=density*height;
    const ctx=canvas.getContext("2d");
    const render=window.createChibiArt(ctx);
    const texture=PIXI.Texture.from(canvas,{
      mipmap:PIXI.MIPMAP_MODES?.OFF ?? 0,
      scaleMode:PIXI.SCALE_MODES?.LINEAR ?? 1,
    });
    return {canvas,ctx,render,texture,density};
  }
  const buffers=[createSlot(1),createSlot(1)];
  let activeIndex=0,targetDensity=1,fitted=false;
  const sprite=root.addChild(new PIXI.Sprite(buffers[0].texture));
  const sequence=window.createChibiPerformance();
  let outfit="default", quiet=false,voice=false,firefly=0,refreshRate=30;
  let faceBottom=neck,faceCenter=width/2,disposed=false;
  function update(dt,focus,mouth=0,rate=window.CHIBI_RATE){
    if(disposed)return "idle";
    const look=focus?{
      x:Math.tanh(((focus.x-root.x)/root.scale.x-faceCenter)/160),
      y:Math.tanh(((focus.y-root.y)/root.scale.y-faceBottom+56)/150),
    }:null;
    const {p,action,fast}=sequence.update(dt,rate,look,mouth,quiet,voice||mouth>.1);
    p.firefly=firefly;
    refreshRate=fast||firefly?60:30;
    faceBottom=neck+p.y+p.headY;
    faceCenter=width/2+p.x+p.headX+80*Math.sin(p.roll+p.tilt);
    const nextIndex=1-activeIndex;
    const slot=buffers[nextIndex];
    const {canvas,ctx,texture}=slot;
    if(slot.density!==targetDensity||canvas.width!==targetDensity*width){
      canvas.width=targetDensity*width;
      canvas.height=targetDensity*height;
      slot.density=targetDensity;
      texture.baseTexture?.setSize?.(canvas.width,canvas.height);
    }
    ctx.setTransform(1,0,0,1,0,0);
    ctx.clearRect(0,0,canvas.width,canvas.height);
    ctx.setTransform(slot.density,0,0,slot.density,canvas.width/2,neck*slot.density);
    slot.render(outfit,p);
    texture.update();
    sprite.texture=texture;
    sprite.scale.set(1/slot.density);
    activeIndex=nextIndex;
    return action;
  }
  update(0,null);
  return {
    root,update,pose:sequence.pose,
    reset(){sequence.pose("idle")},
    get refreshRate(){return refreshRate},
    setVoice(v){voice=v},setQuiet(v){quiet=v},setFirefly(v){firefly=v},
    setOutfit(key){
      if(!suits.includes(key))return false;
      outfit=key;update(0,null);return true;
    },
    fit(w,h){
      if(!w||!h||disposed)return;
      const scale=Math.min(w/width,h/height);
      const pixelScale=scale*(window.devicePixelRatio||1);
      if(!fitted)targetDensity=pixelScale>.78?2:1;
      else if(pixelScale<.74)targetDensity=1;
      else if(pixelScale>.80)targetDensity=2;
      fitted=true;
      root.scale.set(scale);root.position.set((w-width*scale)/2,h-height*scale);
      if(targetDensity!==buffers[activeIndex].density)update(0,null);
    },
    drawToCanvas(targetCtx,targetW,targetH,stageWidth,stageHeight,mirrored=false){
      if(disposed||!targetCtx||stageWidth<=0||stageHeight<=0||targetW<=0||targetH<=0)return false;
      const front=buffers[activeIndex];
      const dx=root.x*targetW/stageWidth;
      const dy=root.y*targetH/stageHeight;
      const dw=width*root.scale.x*targetW/stageWidth;
      const dh=height*root.scale.y*targetH/stageHeight;
      targetCtx.save?.();
      targetCtx.setTransform?.(1,0,0,1,0,0);
      targetCtx.clearRect(0,0,targetW,targetH);
      if(mirrored){
        targetCtx.translate(targetW,0);
        targetCtx.scale(-1,1);
      }
      targetCtx.drawImage(front.canvas,dx,dy,dw,dh);
      targetCtx.restore?.();
      return true;
    },
    drawHitMask(targetCtx,cols,rows,stageWidth,stageHeight){
      if(disposed||!targetCtx||stageWidth<=0||stageHeight<=0||cols<=0||rows<=0)return false;
      const front=buffers[activeIndex];
      const dx=root.x*cols/stageWidth;
      const dy=root.y*rows/stageHeight;
      const dw=width*root.scale.x*cols/stageWidth;
      const dh=height*root.scale.y*rows/stageHeight;
      targetCtx.drawImage(front.canvas,dx,dy,dw,dh);
      return true;
    },
    isHead(y){return y<root.y+root.scale.y*faceBottom},
    touch(x,y,held){
      if(!this.isHead(y))return held?"cling":"happy";
      if(held)return "pet";
      const dx=Math.abs((x-root.x)/root.scale.x-faceCenter);
      return dx>19&&dx<74&&faceBottom-(y-root.y)/root.scale.y<45?"poke":"cute";
    },
    dispose(){
      if(disposed)return;
      disposed=true;
      root.destroy({children:true});
      for(const slot of buffers){
        slot.texture.destroy(true);
        if(slot.canvas&&slot.canvas!==sprite?.texture?.canvas){
          slot.canvas.width=slot.canvas.height=0;
        }
      }
      const kits=window.__chibiPortraitKits;
      if(kits instanceof Map){
        for(const kit of kits.values()){
          if(kit.frontHead)kit.frontHead.width=kit.frontHead.height=0;
          if(kit.skinFace)kit.skinFace.width=kit.skinFace.height=0;
          if(kit.bangsOverEyes)kit.bangsOverEyes.width=kit.bangsOverEyes.height=0;
          if(Array.isArray(kit.eyes))for(const e of kit.eyes)if(e?.image)e.image.width=e.image.height=0;
        }
        kits.clear();
      }
    },
  };
};
