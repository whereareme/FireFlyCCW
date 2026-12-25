"use strict";

// All positions are in character space. The same contact points drive the
// boots, slippers, stockings and skirt, regardless of the outfit.
(() => {
  const {sin, cos, PI, max, min, hypot} = Math;
  const tau = 2 * PI;
  const smooth = x => {
    const u = max(0, min(1, x));
    return u * u * (3 - 2 * u);
  };
  const sides = [-1, 1];
  const leg = s => s < 0 ? "leftLeg" : "rightLeg";
  const arm = s => s < 0 ? "leftArm" : "rightArm";

  function local(p, x, y) {
    const dx = x - p.x, dy = y - p.y;
    return [dx*cos(p.roll) + dy*sin(p.roll), dy*cos(p.roll) - dx*sin(p.roll)];
  }

  // Track the floor in the window rather than under the tilted torso.
  function ankle(p, side, x, height, pitch, bend) {
    const [ax, ay] = local(p, x, 188 - height);
    const vx = ax - side * 18, vy = ay - 91;
    const reach = max(1, hypot(vx, vy));
    // On profile strides the knee follows the circle intersection of two
    // 51-unit links. In front view the bend projects towards the viewer.
    const fold = bend * Math.sqrt(max(0, 51 ** 2 - (reach / 2) ** 2));
    p[leg(side)] = [
      side * 18 + vx / 2 + vy * fold / reach,
      91 + vy / 2 - vx * fold / reach, ax, ay, pitch - p.roll
    ];
  }

  // Free legs swing from the hip and knee instead of scaling along Y.
  function swingLeg(p, s, thigh, shin, pitch) {
    const x = s*18 + 48*sin(thigh), y = 91 + 48*cos(thigh);
    p[leg(s)] = [x, y, x + 49*sin(shin), y + 49*cos(shin), pitch];
  }

  function gait(name, t, p, heading) {
    const run = name.startsWith("run");
    const angle = heading?.angle ?? (name.endsWith("Left") ? -1 :
      name.endsWith("Right") ? 1 : name.endsWith("Back") ? 2 : 0);
    const rear = max(0, Math.abs(angle)-1);
    const profile = 1-Math.abs(1-Math.abs(angle));
    const dir = Math.sign(angle);
    const mix = (vertical, horizontal) => vertical + profile*(horizontal-vertical);
    // Mirror ChibiLife's initial turn and 500/333 ms step cadence.
    const steps = max(0, t - .11) * (run ? 3 : 2);
    const phase = steps * PI;
    const contact = run ? .19 : .34;
    const stride = (run ? .48 : .28) * 2 * 468 * 1256 / 1420;
    const weight = cos(2 * phase - tau * contact);
    const bounce = run ? 8.5 * weight + 4 : 5.5 + 3.8 * weight;
    const flight = run ? sin(PI * max(0, (steps % 1 - 2 * contact) / (1 - 2 * contact))) ** 2 : 0;
    p.rear = rear;
    p.back = rear >= .5;
    p.turn = dir * profile * (run ? .92 : .84);
    // The shoes need a stronger profile than the painted face and dress.
    const sway = sin(phase);
    p.yaw = mix(rear ? 0 : -.23-.04*sway, dir*((run ? .82 : .47) + .02*sway));
    p.bodyYaw = mix(rear ? -.18*sway : -.26-.07*sway, dir*((run ? .45 : .42) + .03*sway));
    p.roll = mix((run ? .052 : .038)*sin(phase-.24),
      dir*(run ? .13 + .017*weight : .038 + .013*weight));
    p.x = 91 * sin(p.roll) + mix(-5*sway,0);
    p.y = bounce;
    p.headY = 1.8 * sin(2 * phase - 1.4);
    p.tilt = -.49 * p.roll + .02 * sin(phase - .5);
    p.wind = -dir * profile * (run ? .88 : .35);
    p.hair = .038 * sin(phase - .9) + dir * profile * .044 * sin(2 * phase - 1.3);
    p.flare = (run ? 6 : 2) + 3 * sin(2 * phase - .8);
    if (run) p.mouth = .46 + .09 * sin(phase);
    // Only select the leading foot on departure. Changing it halfway
    // through a stride would swap the planted and swinging legs.
    const lead = heading?.lead ?? (profile ? dir : -1);
    // With this heel curve the ankles are level at 63.5% of a running
    // step and cross at about 40% profile. Lift the higher shoe through
    // that crossing, fading the correction to zero before ground contact.
    let high=0, clearance=0;
    if(heading?.sweep && flight && dir===(Math.floor(steps)%2 ? -lead : lead)){
      const atLevel=heading.sample((.635-steps%1)/3);
      const crossing=dir*(rear ? 1.6 : .4);
      const delta=atLevel-crossing;
      high=(delta-4*Math.round(delta/4))*heading.sweep>0 ? -dir : dir;
      clearance=35*flight*sin(PI*profile);
    }
    for (const s of sides) {
      const u = (steps / 2 + (s === lead ? 0 : .5)) % 1;
      const swing = max(0, (u - contact) / (1 - contact));
      // During support the planted shoe travels backwards at the desktop's
      // speed. A cubic recovery matches that velocity at both ends.
      const distance = stride * (contact / 2 - u + smooth(swing));
      const lift = sin(PI * swing) ** 2;
      const heel = lift * (1 + .36 * cos(PI * swing));
      // Opposite arm leads the leg, with the wrist lagging slightly at reversal.
      const swingAngle=tau*(u-contact/2);
      const pump=sin(swingAngle-.15);
      const follow=sin(swingAngle-.46);
      // Project the same stride into the new direction before solving the
      // knee. Both views share one support interval and one swing arc.
      const forward = rear ? -pump : pump;
      const push = cos(PI*swing);
      const raised = mix(run ? 32 : 19,run ? 39 : 32)*heel + 10*flight + (high===s ? .72 : -.28)*clearance;
      const pitch = lift*mix(s*(.21+.38*push+(rear ? 0 : .15)),dir*((run ? .52 : .28)+.68*push));
      const hipX = s*18*cos(p.roll);
      const drop = 188 - raised - p.y - 91*cos(p.roll) - s*18*sin(p.roll);
      const span = Math.sqrt(max(0, 101.8**2 - drop**2));
      const reach = distance*(1-.45*lift);
      const x = mix(s*(21+lift*(8+8*push)),hipX+dir*max(-span,min(span,reach)));
      ankle(p,s,x,raised,pitch,mix(s*(.24+.22*lift),dir));
      const knee = p[leg(s)];
      knee[0] += (1-profile)*s*lift*(4-5*push);
      knee[1] -= (1-profile)*lift*(run ? 11 : 7)*(1-.6*push);
      const handX = mix(s*((run ? 44-7*forward : 48-5*forward)+2*sin(swingAngle-.65)),
        s*(run ? 38 : 42)+dir*((run ? 17 : 14)*pump+(run ? 5 : 2)));
      const handY = mix(run ? 66-14*forward-4*follow*follow : 77-7*forward-3*follow*follow,
        (run ? 65-13*pump-4*pump*pump : 80-4*pump-7*pump*pump)+2*sin(swingAngle-.7));
      p[arm(s)] = [handX,handY,run ? "fist" : "relax",
        mix(-s*(.32+.24*forward),-s*.31-dir*(run ? .32 : .24)*follow)];
    }
  }

  function seated(t, p, sleep) {
    const down = smooth((t - .08) / .58);
    const curl = sleep ? smooth((t - .55) / 1.5) : 0;
    const breath = sin(1.74 * t);
    p.sit = down;
    if (!sleep) p.seat = down;
    p.y = down * (sleep ? 13 + 38 * curl : 28) - 4 * sin(PI * down);
    p.roll = down * (sleep ? -.045*curl : .033*sin(2.15*t-.45));
    p.x = 84 * sin(p.roll);
    p.flare = 5 * down;
    p.tilt = -.32 * curl + .024 * sin(1.35 * t);
    p.headX = -8 * curl;
    p.headY = 9 * curl + 2.3 * breath;
    p.hair = .04 * sin(2 * t - .6);
    if (sleep) p.close = smooth((t - .69) / .97);
    for (const s of sides) {
      const beat = 3.6*t + s*PI/2;
      const swing = sleep ? 0 : smooth(t-.58);
      const kick = .72*swing*(.5+.5*sin(beat))**2;
      const rock = .7*swing*cos(beat-.35);
      const lap = sleep ? 0 : down;
      const knee = s*(19 + down - 2*curl) + 17*curl + 4*lap;
      const ky = 143 - 19*down - 8*lap - 8*kick - (23+3*s)*curl;
      // Project most of the seated kick towards the viewer. Both shins
      // swing together as she curls up with the pillow.
      const angle = s*(.022 + .12*kick + .035*swing + .055*rock) + .17*lap - .57*curl;
      const calf = 46 + 8*down - 9*lap - 6*kick - 4*curl;
      p[leg(s)] = [knee, ky, knee + calf*sin(angle), ky + calf*cos(angle),
        s*(.08*down + .36*kick + .14*rock) + .31*curl];
      if (!sleep) p[arm(s)] = [s*(42-4*down), 82, "relax", -s*.35];
    }
  }

  function dock(name, t, p) {
    const breath = sin(1.75 * t);
    if (name === "perch") {
      // The sill is at y=28. Keep both wrists planted while the chin bobs.
      p.y = 8;
      p.ledge = 1;
      p.tilt = -.076 + .055 * sin(t);
      p.headY = 10 + 1.6 * breath;
      for (const s of sides) p[arm(s)] = [s*72, 28-p.y, "grip", s*2.96];
      p.close = smooth((-.53 - sin(1.13 * t)) * 2.3);
      p.sit = 1;
      for (const s of sides) p[leg(s)] = [s * 22, 111, s * 24, 163 + 6 * sin(t * 3 + s), s * .14];
    } else if (name==="peek") {
      const reach = .5+.5*sin(1.81*t);
      p.peek = 1;
      p.roll = -.44-.06*reach;
      p.tilt = .036-.055*reach;
      p.x = 26-10*reach;
      p.y = 8;
      p.turn = -.32;
      p.headX = -10-7*reach;
      p.headY = 1.5*breath;
      p.leftArm = [-49, 24+1.5*breath, "grip", -.62];
      // Invert the torso rotation to keep the palm fixed over the jamb.
      p.rightArm = [...local(p, 39, 56), "grip", PI/2-p.roll];
      p.hair = -.16*p.roll;
      for (const s of sides) swingLeg(p, s, .18, .12, .08);
    } else {
      // The folded hands are shared with the standing gestures.
      const rest=.5+.5*sin(t*1.28);
      p.roll=.055+.018*rest;
      p.tilt=-.135+.024*breath;
      p.x=11+2*rest;
      p.y=3+1.6*rest;
      p.turn=-.17;
      p.hair=.023*breath;
      ankle(p,1,18,0,0,.06);
      ankle(p,-1,-26,2,-.11,-.48);
    }
  }

  function lifted(t, p) {
    const sway = sin(4.2 * t);
    p.y = -23 + 4 * cos(8.4 * t);
    p.roll = .115 * sway;
    p.x = -84 * sin(p.roll);
    p.tilt = -.54 * p.roll;
    p.hair = .16 * sin(4.2 * t - 1.07);
    p.mouth = .54 + .16 * cos(8.4 * t);
    for (const s of sides) {
      const kick = .5 + .5 * sin(8.4 * t + s * PI / 2);
      const radius = 48, hang = 1.05 + .22*sin(4.2*t + s);
      const knee = s*(19-1.5*kick) + 2*sway;
      p[leg(s)] = [knee, 143-8*kick, knee+s*(2+6*kick)+2*sway,
        189-19*kick, s*(.08+.24*kick)];
      p[arm(s)] = [s*(25+.78*radius*sin(hang)), 26+radius*cos(hang), "open", s*(1.5-hang)];
    }
  }

  function cheer(t, p) {
    const phase = max(0, t - .15) % 3.21;
    // Anticipation, free flight, landing, then a shorter answering hop.
    const repeat = phase > 1.5;
    const u = phase - (repeat ? 1.5 : 0);
    const height = repeat ? 26 : 43;
    const duration = repeat ? .48 : .62;
    const air = max(0, min(1, (u - .31) / duration));
    // Round the first and last few milliseconds of flight to roll off
    // the toe and take the load through the ankle on landing.
    const arc = 4 * air * (1 - air);
    const apex = arc * (1 - .84 * (1 - arc) ** 2);
    const tuck = sin(PI * air) ** 2;
    const sink = u < .31 ? sin(PI * u / .31) ** 2 : sin(PI * max(0,min(1, (u - .31 - duration) / .29))) ** 2;
    const arms = smooth((u - .12) / .33) * (1 - smooth((u - .34 - duration) / .33));
    p.y = 12 * sink - height * apex;
    p.tilt = (repeat ? .055 : -.055) * apex;
    p.headY -= 6*arms;
    p.flare = 9 * apex;
    p.hair = .078 * sin(t * 7.4);
    p.close = .94 * smooth((u-.17)/.22) * (1-smooth((u-.56)/.38));
    p.smile = 1;
    p.mouth = .41 + .59 * arms;
    for (const s of sides) {
      const reach=smooth((u-.13-s*.034)/.36)*(1-smooth((u-.38-duration-s*.045)/.41));
      const lead=(repeat?-1:1)*s;
      const arcOut = sin(PI*reach);
      // Open the elbows on takeoff, then draw the fists up beside the
      // cheeks. Leave some flex at the apex instead of locking both arms.
      p[arm(s)] = [s*(45+17*reach+10*arcOut-3*tuck), 78-(94+2*lead)*reach-4*sink-2*tuck,
        "fist", s*(.42*reach-.22)+.06*sin(7.8*t)];
      // Bend into depth. Cancel the body dip at the soles and alternate
      // the higher heel on successive hops.
      const fold = (1+.24*lead)*tuck;
      p[leg(s)] = [s*(18+1.5*sink), 143-6*sink-10*fold,
        s*(20+1.5*sink+3*fold), 189-12*sink-24*fold, s*.26*fold];
    }
  }

  function stretch(t, p) {
    const reach = smooth(t / 1.15) * smooth((4.91 - t) / 1.03);
    const sway = reach * sin(2.25 * (t - 1));
    p.roll = -.14 * sway;
    p.x = 91 * sin(p.roll);
    p.y = -5 * reach;
    p.close = reach;
    p.smile = reach;
    p.headX = -2 * reach;
    p.headY -= 5 * reach;
    p.tilt = -.055 * sway;
    p.mouth = .46 * sin(PI * reach);
    for (const s of sides) {
      // Keep the elbow bent through the middle of the sweep.
      const arcOut = sin(PI*reach);
      p[arm(s)] = [s*(51+6*reach+7*arcOut), 82-94*reach+2*s*sway, "open",
        s*(.32+.28*arcOut)-.08*sway];
      const tip = reach*(1+s*sway)*.5;
      ankle(p, s, 22*s, 6*tip, s*(.05*reach+.16*tip), .18*s);
    }
  }

  function foot(p, s) {
    const [, , x, y] = p[leg(s)];
    return [p.x + x*cos(p.roll) - y*sin(p.roll), p.y + x*sin(p.roll) + y*cos(p.roll)];
  }

  // On a stop or turn, keep the lower foot planted while the other passes
  // over it. Interpolate contacts in screen coordinates so changing the
  // torso angle does not roll a flat sole through the floor.
  const headings=new WeakMap();
  window.chibiBlendFeet = function (from, to, p, u) {
    if (!from.turn && !to.turn || p.sit || p.ledge || p.peek) return;
    const start=sides.map(s=>foot(from,s)), end=sides.map(s=>foot(to,s));
    const marks=start.map(([x,y],i)=>[x+u*(end[i][0]-x),y+u*(end[i][1]-y)]);
    // Interpolate the angle between the feet through the turn, unwrapping
    // it as the destination stride evolves. A linear path can swap knees
    // and put both slippers on the very same pixel at mid-turn.
    const heading=pair=>Math.atan2(pair[1][1]-pair[0][1],pair[1][0]-pair[0][0]);
    const initial=heading(start);
    const turn=heading(end)-initial;
    const delta=turn-tau*Math.round((turn-(headings.get(from)||0))/tau);
    headings.set(from,delta);
    const angle=initial+delta*u;
    const span=marks[1][0]-marks[0][0];
    const height=marks[1][1]-marks[0][1];
    const radius=min(max(40,hypot(span,height)),60/max(.36,Math.abs(sin(angle))));
    const offset=(radius*cos(angle)-span)/2;
    const lift=(radius*sin(angle)-height)/2;
    const contact=max(0,marks[0][1]-lift-189,marks[1][1]+lift-189);
    marks[0][0]-=offset;marks[1][0]+=offset;
    marks[0][1]-=lift+contact;marks[1][1]+=lift-contact;
    for (const [i,s] of sides.entries()) {
      const [x,y]=foot(p,s);
      const dx=marks[i][0]-x, dy=marks[i][1]-y;
      const pose=p[leg(s)];
      const ax=dx*cos(p.roll)+dy*sin(p.roll), ay=dy*cos(p.roll)-dx*sin(p.roll);
      pose[0]+=.5*ax-.33*dy*p.turn;
      pose[1]+=.6*ay;
      pose[2]+=ax;pose[3]+=ay;
      pose[1]=min(pose[1],pose[3]-7);
    }
  };

  window.chibiLocomotion = function (name, t, p, heading) {
    switch (name) {
      case "sit": case "sleep": seated(t, p, name === "sleep"); break;
      case "perch": case "lean": case "peek": dock(name, t, p); break;
      case "lift": lifted(t, p); break;
      case "happy": cheer(t, p); break;
      case "stretch": stretch(t, p); break;
      default:
        if (/^(walk|run)(Left|Right|Front|Back)$/.test(name)) gait(name, t, p, heading);
    }
  };
})();
