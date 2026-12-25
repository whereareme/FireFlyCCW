"use strict";

// One continuously redrawn surface per desk pet. No pose atlas downloads
// or outfit-specific transition strips participate in this renderer.
window.createChibi = async function () {
  const suits=Object.keys(await window.loadChibiReferences());
  const root=new PIXI.Container();
  root.visible=false;
  const canvas=document.createElement("canvas");
  const width=560,height=468,neck=256;
  canvas.width=width;canvas.height=height;
  const ctx=canvas.getContext("2d");
  const render=window.createChibiArt(ctx);
  const texture=PIXI.Texture.from(canvas,{mipmap:PIXI.MIPMAP_MODES.ON});
  const sprite=root.addChild(new PIXI.Sprite(texture));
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
    ctx.setTransform(1,0,0,1,0,0);
    ctx.clearRect(0,0,canvas.width,canvas.height);
    const density=canvas.width/width;
    ctx.setTransform(density,0,0,density,canvas.width/2,neck*density);
    render(outfit,p);
    texture.update();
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
      if(!w||!h)return;
      const scale=Math.min(w/width,h/height);
      const density=scale*(window.devicePixelRatio||1)>.78?2:1;
      if(canvas.width!==density*width){
        canvas.width=density*width;canvas.height=density*height;
        texture.baseTexture.setSize(canvas.width,canvas.height);
        sprite.scale.set(1/density);update(0,null);
      }
      root.scale.set(scale);root.position.set((w-width*scale)/2,h-height*scale);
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
      disposed=true;root.destroy({children:true});texture.destroy(true);
    },
  };
};
