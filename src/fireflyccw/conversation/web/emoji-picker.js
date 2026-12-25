(() => {
  const RECENT_KEY = "fireflyccw.emoji.recent.v1";
  const MAX_RECENT = 24;
  const STICKER_TOKEN_RE = /\[\[sticker:([a-z0-9_-]+)\]\]/g;
  const THEME_STICKER_CATEGORY = {classic: "stickers", spring: "stickers_jk", afterflare: "stickers_moguang", sam: "stickers_sam"};

  const FIREFLY_STICKERS = [
    {
      id: "happy",
      label: "开心",
      name: "流萤 开心 耶 微笑 比耶 happy cheer smile",
      src: "assets/stickers/firefly_happy.png",
    },
    {
      id: "cake",
      label: "吃蛋糕卷",
      name: "流萤 吃蛋糕 橡木蛋糕卷 甜点 好吃 饿 cake dessert",
      src: "assets/stickers/firefly_cake.png",
    },
    {
      id: "cat",
      label: "猫耳卖萌",
      name: "流萤 猫耳 喵 卖萌 可爱 小猫 cat cute meow",
      src: "assets/stickers/firefly_cat.png",
    },
    {
      id: "thinking",
      label: "歪头思考",
      name: "流萤 思考 疑惑 问号 想想 think curious",
      src: "assets/stickers/firefly_thinking.png",
    },
    {
      id: "sweat",
      label: "慌张擦汗",
      name: "流萤 擦汗 慌张 尴尬 糟糕 累 sweat oops",
      src: "assets/stickers/firefly_sweat.png",
    },
    {
      id: "cry",
      label: "委屈泪目",
      name: "流萤 委屈 哭 泪目 难过 可怜 cry sad",
      src: "assets/stickers/firefly_cry.png",
    },
    {
      id: "sunglasses",
      label: "墨镜耍帅",
      name: "流萤 墨镜 酷 帅 点赞 sunglasses cool",
      src: "assets/stickers/firefly_sunglasses.png",
    },
    {
      id: "ignite",
      label: "点燃星海",
      name: "流萤 点燃星海 加油 燃起来 努力 战斗 萨姆 ignite fire",
      src: "assets/stickers/firefly_ignite.png",
    },
    {
      id: "love",
      label: "比心",
      name: "流萤 比心 喜欢 爱心 贴贴 温暖 love heart",
      src: "assets/stickers/firefly_love.png",
    },
    {
      id: "sleepy",
      label: "困困晚安",
      name: "流萤 困 睡觉 晚安 打哈欠 揉眼睛 sleepy goodnight",
      src: "assets/stickers/firefly_sleepy.png",
    },
    {
      id: "angry",
      label: "鼓腮生气",
      name: "流萤 生气 鼓腮 哼 不开心 气呼呼 angry pout",
      src: "assets/stickers/firefly_angry.png",
    },
    {
      id: "shock",
      label: "震惊呆愣",
      name: "流萤 震惊 呆愣 惊讶 居然 意外 shock surprised",
      src: "assets/stickers/firefly_shock.png",
    },
    {
      id: "shy",
      label: "害羞捂脸",
      name: "流萤 害羞 脸红 捂脸 不好意思 shy blush",
      src: "assets/stickers/firefly_shy.png",
    },
    {
      id: "tea",
      label: "喝热茶",
      name: "流萤 喝茶 热茶 休息 放松 歇会儿 tea relax",
      src: "assets/stickers/firefly_tea.png",
    },
    {
      id: "notebook",
      label: "记手账",
      name: "流萤 手账 记笔记 写日记 认真 notebook journal",
      src: "assets/stickers/firefly_notebook.png",
    },
    {
      id: "wave",
      label: "挥手打招呼",
      name: "流萤 你好 挥手 嗨 拜拜 再见 wave hi bye",
      src: "assets/stickers/firefly_wave.png",
    },
  ];

  const FIREFLY_JK_STICKERS = [
    {
      id: "jk_letter",
      label: "春日手信",
      group: "春日手信",
      name: "流萤 春日手信 JK 制服 情书 信封 樱花 手信 jk letter sakura",
      src: "assets/stickers/firefly_jk_letter.png",
    },
    {
      id: "jk_sakura",
      label: "赏樱微笑",
      group: "春日手信",
      name: "流萤 春日手信 JK 樱花 微笑 花瓣 春天 温柔 jk sakura smile",
      src: "assets/stickers/firefly_jk_sakura.png",
    },
    {
      id: "jk_wink",
      label: "俏皮眨眼",
      group: "春日手信",
      name: "流萤 春日手信 JK 眨眼 俏皮 可爱 耶 jk wink cute",
      src: "assets/stickers/firefly_jk_wink.png",
    },
    {
      id: "jk_study",
      label: "认真听课",
      group: "春日手信",
      name: "流萤 春日手信 JK 学习 听课 笔记 看书 校园 认真 jk study book",
      src: "assets/stickers/firefly_jk_study.png",
    },
    {
      id: "jk_boba",
      label: "喝奶茶",
      group: "春日手信",
      name: "流萤 春日手信 JK 奶茶 喝奶茶 甜品 开心 校园 jk boba milktea",
      src: "assets/stickers/firefly_jk_boba.png",
    },
    {
      id: "jk_shy",
      label: "校园害羞",
      group: "春日手信",
      name: "流萤 春日手信 JK 害羞 脸红 对手指 不好意思 jk shy blush",
      src: "assets/stickers/firefly_jk_shy.png",
    },
    {
      id: "jk_cheer",
      label: "放学加油",
      group: "春日手信",
      name: "流萤 春日手信 JK 加油 冲呀 欢呼 开心 放学 jk cheer fight",
      src: "assets/stickers/firefly_jk_cheer.png",
    },
    {
      id: "jk_bye",
      label: "放学拜拜",
      group: "春日手信",
      name: "流萤 春日手信 JK 放学 拜拜 再见 挥手 书包 jk bye wave",
      src: "assets/stickers/firefly_jk_bye.png",
    },
  ];

  const FIREFLY_SAM_STICKERS = [
    {
      id: "sam_ignite",
      label: "点燃星海",
      group: "萨姆",
      name: "萨姆 机甲 流萤 点燃星海 燃起来 火焰 决战 战斗 sam mecha ignite fire",
      src: "assets/stickers/firefly_sam_ignite.png",
    },
    {
      id: "sam_thumbsup",
      label: "任务完成",
      group: "萨姆",
      name: "萨姆 机甲 流萤 点赞 很棒 任务完成 帅 酷 sam mecha thumbsup cool ok",
      src: "assets/stickers/firefly_sam_thumbsup.png",
    },
    {
      id: "sam_ready",
      label: "进入战斗",
      group: "萨姆",
      name: "萨姆 机甲 流萤 战斗 准备 就绪 出击 武装 sam mecha ready battle",
      src: "assets/stickers/firefly_sam_ready.png",
    },
    {
      id: "sam_protect",
      label: "保护你",
      group: "萨姆",
      name: "萨姆 机甲 流萤 保护 护盾 守护 放心 交给我 sam mecha protect shield",
      src: "assets/stickers/firefly_sam_protect.png",
    },
    {
      id: "sam_question",
      label: "待机疑惑",
      group: "萨姆",
      name: "萨姆 机甲 流萤 疑惑 问号 歪头 思考 待机 sam mecha question think",
      src: "assets/stickers/firefly_sam_question.png",
    },
    {
      id: "sam_cake",
      label: "机甲捧蛋糕",
      group: "萨姆",
      name: "萨姆 机甲 流萤 蛋糕 橡木蛋糕卷 甜点 反差萌 可爱 sam mecha cake cute",
      src: "assets/stickers/firefly_sam_cake.png",
    },
    {
      id: "sam_overheat",
      label: "过热冒烟",
      group: "萨姆",
      name: "萨姆 机甲 流萤 过热 冒烟 脸红 慌张 擦汗 害羞 sam mecha overheat steam shy",
      src: "assets/stickers/firefly_sam_overheat.png",
    },
    {
      id: "sam_salute",
      label: "铁骑敬礼",
      group: "萨姆",
      name: "萨姆 机甲 流萤 敬礼 格拉默铁骑 收到 明白 致敬 sam mecha salute",
      src: "assets/stickers/firefly_sam_salute.png",
    },
  ];

  const FIREFLY_MOGUANG_STICKERS = [
    {
      id: "mg_hourglass",
      label: "轻捧沙漏",
      group: "流萤·末光",
      name: "流萤 末光 沙漏 时光 思念 陪伴 温柔 moguang afterflare hourglass time",
      src: "assets/stickers/firefly_mg_hourglass.png",
    },
    {
      id: "mg_smile",
      label: "末光微笑",
      group: "流萤·末光",
      name: "流萤 末光 微笑 开心 治愈 温柔 闪耀 moguang afterflare smile happy",
      src: "assets/stickers/firefly_mg_smile.png",
    },
    {
      id: "mg_wish",
      label: "星光许愿",
      group: "流萤·末光",
      name: "流萤 末光 许愿 祈祷 拜托 希望 星光 moguang afterflare wish pray please",
      src: "assets/stickers/firefly_mg_wish.png",
    },
    {
      id: "mg_wings",
      label: "蝶翼绽放",
      group: "流萤·末光",
      name: "流萤 末光 蝶翼 展翼 加油 闪耀 冲呀 燃起来 moguang afterflare wings cheer shine",
      src: "assets/stickers/firefly_mg_wings.png",
    },
    {
      id: "mg_shy",
      label: "蝶影害羞",
      group: "流萤·末光",
      name: "流萤 末光 害羞 脸红 捂脸 不好意思 贴贴 蝴蝶 moguang afterflare shy blush",
      src: "assets/stickers/firefly_mg_shy.png",
    },
    {
      id: "mg_thinking",
      label: "凝视时光",
      group: "流萤·末光",
      name: "流萤 末光 思考 疑惑 问号 发呆 想想 moguang afterflare thinking curious wonder",
      src: "assets/stickers/firefly_mg_thinking.png",
    },
    {
      id: "mg_tear",
      label: "泪光轻落",
      group: "流萤·末光",
      name: "流萤 末光 泪目 感动 委屈 不舍 难过 哭 moguang afterflare tear cry touched",
      src: "assets/stickers/firefly_mg_tear.png",
    },
    {
      id: "mg_goodnight",
      label: "星河晚安",
      group: "流萤·末光",
      name: "流萤 末光 晚安 困 休息 星星 月亮 温柔 moguang afterflare goodnight sleepy moon",
      src: "assets/stickers/firefly_mg_goodnight.png",
    },
  ];

  const FIREFLY_MOOD_STICKERS = [
    ["really", "就这？", "挑衅 质疑"],
    ["clap", "好厉害哦", "鼓掌 反话"],
    ["littlefish", "杂鱼～", "小鱼 嘲讽 zako"],
    ["again", "又是这句", "复读 无聊"],
    ["mad", "急啦？", "破防 着急"],
    ["spare", "放你一马", "原谅 和好"],
    ["sideeye", "侧目", "怀疑 不悦"],
    ["stop", "打住", "制止 停止"],
    ["fume", "炸毛", "生气 恼火"],
    ["smug", "偷笑", "得意 坏笑"],
    ["zako", "拎小鱼", "杂鱼 无字"],
    ["calm", "消气", "别扭 傲娇"],
  ].map(([id, label, tags]) => ({
    id: "mood_" + id, label, name: "流萤 斗嘴 " + label + " " + tags,
    src: "assets/stickers/firefly_mood_" + id + ".png",
  }));
  function voiceStickers(prefix, voice, labels) {
    return labels.map(([suffix, label]) => {
      const id = prefix + "_" + suffix;
      return {id, label, name: voice + "流萤 " + label, src: "assets/stickers/firefly_" + id + ".png"};
    });
  }
  const CLING_STICKERS = voiceStickers("cling", "病娇", [
    ["who","在看谁？"],
    ["only","只看我嘛"],
    ["jealous","吃醋了"],
    ["wait","等你好久"],
    ["closer","过来一点"],
    ["stay","再陪一会"],
    ["whom","谁呀？"],
    ["promise","说好了哦"],
    ["favor","哼，偏心"],
    ["stayhere","别走嘛"],
  ]);
  const SHARP_STICKERS = voiceStickers("sharp", "毒舌", [
    ["zero","零分"],
    ["story","你继续编"],
    ["point","说重点"],
    ["logic","逻辑呢？"],
    ["talk","就你会说"],
    ["win","算你厉害"],
    ["prize","奖励你"],
    ["fine","行行行"],
    ["dream","想得美"],
    ["note","记你一笔"],
  ]);
  const TSUNDERE_STICKERS = voiceStickers("tsundere", "傲娇", [
    ["deny","才没有"],
    ["proud","那当然"],
    ["look","看好了"],
    ["casual","顺手而已"],
    ["shy","不许笑"],
    ["wait","等一下"],
    ["praise","再夸一句"],
    ["happy","有点开心"],
    ["stay","陪陪我"],
    ["miss","想你了"],
  ]);
  const ALL_STICKERS = [
    ...TSUNDERE_STICKERS,
    ...CLING_STICKERS,
    ...SHARP_STICKERS,
    ...FIREFLY_MOOD_STICKERS,
    ...FIREFLY_STICKERS,
    ...FIREFLY_MOGUANG_STICKERS,
    ...FIREFLY_JK_STICKERS,
    ...FIREFLY_SAM_STICKERS,
  ];
  const STICKER_BY_ID = new Map(ALL_STICKERS.map(sticker => [sticker.id, sticker]));
  function toStickerItems(list) {
    return list.map(sticker => ({
      text: `[[sticker:${sticker.id}]]`,
      name: sticker.name,
      label: sticker.label,
      group: sticker.group || "",
      stickerId: sticker.id,
      src: sticker.src,
      sticker: true,
    }));
  }
  const STICKER_ITEMS = toStickerItems(FIREFLY_STICKERS);
  const MOGUANG_STICKER_ITEMS = toStickerItems(FIREFLY_MOGUANG_STICKERS);
  const JK_STICKER_ITEMS = toStickerItems(FIREFLY_JK_STICKERS);
  const SAM_STICKER_ITEMS = toStickerItems(FIREFLY_SAM_STICKERS);

  const CATEGORIES = [
    { id: "recent", label: "最近", layout: "emoji", items: [] },
    { id: "stickers", label: "流萤常服", layout: "sticker", items: STICKER_ITEMS },
    { id: "stickers_mood", label: "流萤·斗嘴", layout: "sticker", items: toStickerItems(FIREFLY_MOOD_STICKERS) },
    { id: "stickers_tsundere", label: "傲娇流萤", layout: "sticker", items: toStickerItems(TSUNDERE_STICKERS) },
    { id: "stickers_cling", label: "病娇流萤", layout: "sticker", items: toStickerItems(CLING_STICKERS) },
    { id: "stickers_sharp", label: "毒舌流萤", layout: "sticker", items: toStickerItems(SHARP_STICKERS) },
    { id: "stickers_moguang", label: "流萤·末光", layout: "sticker", items: MOGUANG_STICKER_ITEMS },
    { id: "stickers_jk", label: "春日手信", layout: "sticker", items: JK_STICKER_ITEMS },
    { id: "stickers_sam", label: "萨姆机甲", layout: "sticker", items: SAM_STICKER_ITEMS },
    {
      id: "frequent",
      label: "常用",
      layout: "emoji",
      items: [
        { text: "😊", name: "微笑 开心 happy smile" },
        { text: "😄", name: "大笑 高兴 laugh joy" },
        { text: "😆", name: "嘻嘻 哈哈 grin" },
        { text: "🥰", name: "喜欢 温暖 可爱 love cute" },
        { text: "🥹", name: "感动 泪目 委屈 touched" },
        { text: "😅", name: "擦汗 尴尬 累 sweat oops" },
        { text: "🤔", name: "思考 疑问 think" },
        { text: "😮", name: "惊讶 意外 wow surprised" },
        { text: "😳", name: "害羞 脸红 blush shy" },
        { text: "😢", name: "难过 伤心 sad" },
        { text: "😭", name: "大哭 哭泣 cry" },
        { text: "😤", name: "生气 哼 鼓劲 angry hmph" },
        { text: "🙄", name: "无语 白眼 speechless" },
        { text: "😴", name: "困 睡觉 晚安 sleep" },
        { text: "🫠", name: "融化 累瘫 melt" },
        { text: "😌", name: "安心 释然 relieved" },
        { text: "🫶", name: "比心 感谢 heart hands" },
        { text: "👍", name: "点赞 很棒 good thumbs up" },
        { text: "🙌", name: "欢呼 太好了 cheer" },
        { text: "🙏", name: "拜托 谢谢 please thanks" },
        { text: "✨", name: "闪耀 星星 火萤 sparkle star firefly" },
        { text: "🌙", name: "月亮 夜空 晚安 moon night" },
        { text: "🔥", name: "燃烧 点燃星海 燃起来 fire ignite" },
        { text: "🍰", name: "蛋糕 橡木蛋糕卷 甜点 cake dessert" },
      ],
    },
    {
      id: "faces",
      label: "表情",
      layout: "emoji",
      items: [
        { text: "🙂", name: "轻笑 微笑 slight smile" },
        { text: "😉", name: "眨眼 俏皮 wink" },
        { text: "😁", name: "露齿笑 开心 beam" },
        { text: "😋", name: "好吃 馋 甜点 yummy" },
        { text: "😎", name: "墨镜 酷 帅 sunglasses cool" },
        { text: "🥳", name: "庆祝 派对 party" },
        { text: "🤗", name: "抱抱 拥抱 hug" },
        { text: "🤭", name: "偷笑 捂嘴 giggle" },
        { text: "🤫", name: "嘘 秘密 shh" },
        { text: "🤨", name: "挑眉 怀疑 eyebrow" },
        { text: "😐", name: "呆愣 面无表情 blank" },
        { text: "😶", name: "沉默 无言 silent" },
        { text: "😏", name: "得意 坏笑 smirk" },
        { text: "😔", name: "失落 低落 pensive" },
        { text: "😞", name: "沮丧 失望 disappointed" },
        { text: "😣", name: "苦恼 纠结 persevere" },
        { text: "😩", name: "好累 疲惫 weary" },
        { text: "🥺", name: "可怜 拜托 pleading" },
        { text: "😠", name: "发火 气人 angry" },
        { text: "🤯", name: "震惊 炸裂 mind blown" },
        { text: "😱", name: "吓一跳 惊呆 scream" },
        { text: "😨", name: "害怕 慌 fearful" },
        { text: "🤒", name: "生病 发烧 sick" },
        { text: "🤧", name: "打喷嚏 感冒 sneeze" },
        { text: "👋", name: "挥手 你好 再见 wave hi bye" },
        { text: "👌", name: "好的 没问题 ok" },
        { text: "✌️", name: "耶 胜利 peace" },
        { text: "💪", name: "加油 努力 fight" },
        { text: "👏", name: "鼓掌 夸夸 clap" },
        { text: "🤝", name: "握手 合作 handshake" },
        { text: "❤️", name: "爱心 喜欢 heart love" },
        { text: "💕", name: "心动 贴贴 hearts" },
      ],
    },
    {
      id: "firefly",
      label: "星海与日常",
      layout: "emoji",
      items: [
        { text: "✨", name: "萤火 闪亮 sparkle firefly" },
        { text: "🌟", name: "星星 星海 glowing star" },
        { text: "⭐", name: "星光 star" },
        { text: "🌠", name: "流星 许愿 shooting star" },
        { text: "🌌", name: "银河 星海 milky way" },
        { text: "🌙", name: "弯月 夜晚 moon" },
        { text: "🔥", name: "点燃星海 火焰 fire" },
        { text: "🦋", name: "蝴蝶 轻盈 butterfly" },
        { text: "🍃", name: "晚风 树叶 breeze leaf" },
        { text: "🌸", name: "樱花 春日手信 sakura flower" },
        { text: "🌻", name: "向日葵 阳光 sunflower" },
        { text: "🌈", name: "彩虹 晴天 rainbow" },
        { text: "🌧️", name: "下雨 雨天 rain" },
        { text: "☀️", name: "太阳 天晴 sun" },
        { text: "🎇", name: "烟花 庆祝 fireworks" },
        { text: "🎉", name: "礼花 恭喜 celebration" },
        { text: "🍰", name: "橡木蛋糕卷 蛋糕 cake" },
        { text: "🧁", name: "纸杯蛋糕 甜品 cupcake" },
        { text: "🍮", name: "布丁 甜点 pudding" },
        { text: "🍓", name: "草莓 水果 strawberry" },
        { text: "☕", name: "咖啡 提神 coffee" },
        { text: "🧋", name: "奶茶 饮品 boba tea" },
        { text: "🍵", name: "热茶 休息 tea" },
        { text: "🍜", name: "热菜 拉面 吃饭 ramen food" },
        { text: "🐱", name: "猫耳 小猫 喵 cat" },
        { text: "🐾", name: "猫爪 脚印 paw" },
        { text: "📖", name: "手账 看书 笔记 notebook book" },
        { text: "💌", name: "信笺 手信 letter" },
        { text: "🎧", name: "耳机 听歌 music" },
        { text: "🎮", name: "游戏 玩游戏 game" },
        { text: "💻", name: "电脑 写代码 laptop code" },
        { text: "🎀", name: "蝴蝶结 礼物 ribbon" },
      ],
    },
    {
      id: "kaomoji",
      label: "颜文字",
      layout: "kaomoji",
      items: [
        { text: "(´▽｀)", name: "微笑 温柔 开心 smile", kaomoji: true },
        { text: "(｡•̀ᴗ-)✧", name: "俏皮 眨眼 wink", kaomoji: true },
        { text: "(๑•̀ㅂ•́)و✧", name: "加油 干劲 fight", kaomoji: true },
        { text: "(｡◕‿◕｡)", name: "期待 乖巧 cute", kaomoji: true },
        { text: "ヽ(✿ﾟ▽ﾟ)ノ", name: "开心 撒花 happy", kaomoji: true },
        { text: "ヾ(≧▽≦*)o", name: "超开心 欢呼 excited", kaomoji: true },
        { text: "(*/ω＼*)", name: "害羞 捂脸 shy", kaomoji: true },
        { text: "(〃∀〃)", name: "脸红 心动 blush", kaomoji: true },
        { text: "(=^･ω･^=)", name: "小猫 猫耳 喵 cat", kaomoji: true },
        { text: "(´・ω・｀)", name: "委屈 失落 sad", kaomoji: true },
        { text: "(｡•́︿•̀｡)", name: "难过 撇嘴 upset", kaomoji: true },
        { text: "(つд⊂)", name: "揉眼 哭泣 cry", kaomoji: true },
        { text: "QAQ", name: "泪目 难受 cry qaq", kaomoji: true },
        { text: "(>_<)", name: "糟糕 尴尬 oops", kaomoji: true },
        { text: "(；′⌒`)", name: "叹气 苦恼 sigh", kaomoji: true },
        { text: "(°ー°〃)", name: "呆愣 擦汗 blank sweat", kaomoji: true },
        { text: "(；一_一)", name: "无语 嫌弃 speechless", kaomoji: true },
        { text: "(ง •̀_•́)ง", name: "努力 冲呀 cheer", kaomoji: true },
        { text: "(´-ω-`)", name: "安静 困 休息 sleepy", kaomoji: true },
        { text: "( ・∀・)", name: "轻松 淡定 calm", kaomoji: true },
        { text: "o(*￣▽￣*)ブ", name: "得意 开心 proud", kaomoji: true },
      ],
    },
  ];

  const ALL_ITEMS = [];
  const SEEN = new Set();
  for (const category of CATEGORIES) {
    for (const item of category.items) {
      if (SEEN.has(item.text)) continue;
      SEEN.add(item.text);
      ALL_ITEMS.push(item);
    }
  }
  const ITEM_BY_TEXT = new Map(ALL_ITEMS.map(item => [item.text, item]));

  function loadRecent() {
    try {
      const raw = window.localStorage?.getItem(RECENT_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      return parsed
        .filter(text => typeof text === "string" && text.length > 0 && text.length <= 48)
        .slice(0, MAX_RECENT);
    } catch {
      return [];
    }
  }

  function saveRecent(list) {
    try {
      window.localStorage?.setItem(RECENT_KEY, JSON.stringify(list.slice(0, MAX_RECENT)));
    } catch {
      // Ignore storage quota / privacy mode errors.
    }
  }

  function parseMessageSegments(rawText) {
    const source = String(rawText || "");
    const segments = [];
    let lastIndex = 0;
    let hasSticker = false;
    let hasText = false;
    STICKER_TOKEN_RE.lastIndex = 0;
    let match;
    while ((match = STICKER_TOKEN_RE.exec(source)) !== null) {
      const sticker = STICKER_BY_ID.get(match[1]);
      if (!sticker) continue;
      if (match.index > lastIndex) {
        const chunk = source.slice(lastIndex, match.index);
        if (chunk.trim()) hasText = true;
        segments.push({ type: "text", value: chunk });
      }
      hasSticker = true;
      segments.push({ type: "sticker", sticker });
      lastIndex = match.index + match[0].length;
    }
    if (lastIndex < source.length) {
      const tail = source.slice(lastIndex);
      if (tail.trim()) hasText = true;
      segments.push({ type: "text", value: tail });
    }
    return { segments, hasSticker, stickerOnly: hasSticker && !hasText };
  }

  function stickerPrefix(sticker) {
    if (sticker?.group === "萨姆") return "萨姆";
    if (sticker?.group === "春日手信") return "流萤(春日手信)";
    if (sticker?.group === "流萤·末光") return "流萤(末光)";
    return "流萤";
  }

  function formatStickerPreview(text) {
    return String(text || "").replace(STICKER_TOKEN_RE, (full, id) => {
      const sticker = STICKER_BY_ID.get(id);
      return sticker ? `[${stickerPrefix(sticker)} · ${sticker.label}]` : full;
    });
  }

  function renderMessageContent(container, rawText, { isAssistant = false, streaming = false } = {}) {
    const parsed = parseMessageSegments(rawText);
    if (!parsed.hasSticker) {
      if (isAssistant && window.fireflyMarkdown) {
        if (streaming && window.fireflyMarkdown.renderStreaming) {
          window.fireflyMarkdown.renderStreaming(container, rawText);
        } else {
          window.fireflyMarkdown.render(container, rawText);
        }
      } else {
        container.textContent = rawText;
      }
      return { hasSticker: false, stickerOnly: false };
    }

    container.replaceChildren();
    let stickerRow = null;
    for (const seg of parsed.segments) {
      if (seg.type === "text") {
        const trimmed = seg.value.trim();
        if (!trimmed) continue;
        stickerRow = null;
        const part = document.createElement("div");
        part.className = "message-text-segment";
        if (isAssistant && window.fireflyMarkdown) {
          if (streaming && window.fireflyMarkdown.renderStreaming) {
            window.fireflyMarkdown.renderStreaming(part, trimmed);
          } else {
            window.fireflyMarkdown.render(part, trimmed);
          }
        } else {
          part.textContent = trimmed;
        }
        container.append(part);
      } else {
        if (!stickerRow) {
          stickerRow = document.createElement("div");
          stickerRow.className = "chat-sticker-row";
          container.append(stickerRow);
        }
        const figure = document.createElement("figure");
        figure.className = "chat-sticker";
        figure.dataset.stickerId = seg.sticker.id;
        const img = document.createElement("img");
        img.className = "chat-sticker-img";
        img.src = seg.sticker.src;
        img.alt = `${stickerPrefix(seg.sticker)}贴图：${seg.sticker.label}`;
        img.title = `${stickerPrefix(seg.sticker)} · ${seg.sticker.label}`;
        img.draggable = false;
        figure.append(img);
        stickerRow.append(figure);
      }
    }
    return { hasSticker: true, stickerOnly: parsed.stickerOnly };
  }

  function createEmojiPicker(options = {}) {
    const wrap = document.getElementById("emoji-picker-wrap");
    const trigger = document.getElementById("emoji-trigger");
    const popover = document.getElementById("emoji-popover");
    const closeBtn = document.getElementById("emoji-popover-close");
    const searchInput = document.getElementById("emoji-search");
    const tabsHost = document.getElementById("emoji-tabs");
    const grid = document.getElementById("emoji-grid");
    const preview = document.getElementById("emoji-preview");
    const hint = document.querySelector(".emoji-hint");
    const input = document.getElementById("input");

    if (!wrap || !trigger || !popover || !tabsHost || !grid || !input) {
      return {
        close() {},
        setMode() {},
      };
    }

    let recent = loadRecent();
    let activeCategory = recent.length ? "recent" : "stickers";
    let manuallyPickedCategory = false;
    let lastTheme = document.documentElement.dataset.fireflyTheme || "classic";
    let isOpen = false;
    let savedSelection = null;
    const onSendSticker = typeof options.onSendSticker === "function" ? options.onSendSticker : null;

    function recordRecent(text) {
      recent = [text, ...recent.filter(item => item !== text)].slice(0, MAX_RECENT);
      saveRecent(recent);
    }

    function insertText(text) {
      const currentValue = input.value;
      const start =
        savedSelection && savedSelection.length === currentValue.length
          ? savedSelection.start
          : (input.selectionStart ?? currentValue.length);
      const end =
        savedSelection && savedSelection.length === currentValue.length
          ? savedSelection.end
          : (input.selectionEnd ?? start);
      const nextValue = currentValue.slice(0, start) + text + currentValue.slice(end);
      const caret = start + text.length;
      input.value = nextValue;
      input.focus();
      try {
        input.setSelectionRange(caret, caret);
      } catch {
        // Ignore if textarea is not selectable.
      }
      savedSelection = { start: caret, end: caret, length: nextValue.length };
      input.dispatchEvent(new Event("input", { bubbles: true }));
      recordRecent(text);
    }

    function renderTabs() {
      tabsHost.replaceChildren();
      const hasQuery = Boolean(searchInput?.value.trim());
      for (const category of CATEGORIES) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "emoji-tab";
        btn.setAttribute("role", "tab");
        btn.dataset.emojiTab = category.id;
        btn.setAttribute("aria-selected", String(!hasQuery && activeCategory === category.id));
        btn.textContent = category.label;
        btn.onclick = () => {
          if (searchInput) searchInput.value = "";
          activeCategory = category.id;
          manuallyPickedCategory = true;
          renderTabs();
          renderGrid();
        };
        tabsHost.append(btn);
      }
    }

    function labelFor(item) {
      if (item.sticker) return `${stickerPrefix(item)} · ${item.label}`;
      const chinese = (item.name || "").split(/\s+/).filter(token => !/^[a-z0-9_-]+$/i.test(token));
      return chinese.length ? chinese.slice(0, 2).join(" · ") : item.text;
    }

    function itemsForDisplay() {
      const query = (searchInput?.value || "").trim().toLowerCase();
      if (query) {
        const matched = ALL_ITEMS.filter(item =>
          item.text.toLowerCase().includes(query) || (item.name || "").toLowerCase().includes(query),
        );
        const allStickers = matched.length > 0 && matched.every(item => item.sticker);
        const allKaomoji = matched.length > 0 && matched.every(item => item.kaomoji);
        return {
          items: matched,
          layout: allStickers ? "sticker" : allKaomoji ? "kaomoji" : "emoji",
          emptyText: "没有找到匹配的表情或贴图，换个关键词试试。",
        };
      }
      if (activeCategory === "recent") {
        const recentItems = recent.map(text => ITEM_BY_TEXT.get(text) || { text, name: text, kaomoji: text.length > 4 });
        const allStickers = recentItems.length > 0 && recentItems.every(item => item.sticker);
        const allKaomoji = recentItems.length > 0 && recentItems.every(item => item.kaomoji);
        return {
          items: recentItems,
          layout: allStickers ? "sticker" : allKaomoji ? "kaomoji" : "emoji",
          emptyText: "还没有最近使用的表情，去“流萤贴图”或“常用”里挑一个吧。",
        };
      }
      const category = CATEGORIES.find(item => item.id === activeCategory) || CATEGORIES[1];
      return {
        items: category.items,
        layout: category.layout,
        emptyText: "暂无表情。",
      };
    }

    function renderGrid() {
      const { items, layout, emptyText } = itemsForDisplay();
      grid.dataset.layout = layout;
      if (hint) {
        hint.textContent = layout === "sticker" ? "点击直发 · Shift 插入" : "按住 Shift 连选";
      }
      grid.replaceChildren();
      if (!items.length) {
        const empty = document.createElement("p");
        empty.className = "emoji-empty";
        empty.textContent = emptyText;
        grid.append(empty);
        return;
      }
      for (const item of items) {
        const btn = document.createElement("button");
        btn.type = "button";
        const caption = labelFor(item);
        if (item.sticker) {
          btn.className = "emoji-item is-sticker";
          btn.dataset.stickerId = item.stickerId;
          const thumb = document.createElement("img");
          thumb.className = "emoji-sticker-thumb";
          thumb.src = item.src;
          thumb.alt = caption;
          thumb.draggable = false;
          const cap = document.createElement("span");
          cap.className = "emoji-sticker-label";
          cap.textContent = item.label;
          btn.append(thumb, cap);
          btn.title = `${caption}（点击直接发送，Shift+点击插入输入框）`;
          btn.setAttribute("aria-label", `发送贴图 ${caption}`);
        } else {
          btn.className = item.kaomoji ? "emoji-item is-kaomoji" : "emoji-item";
          btn.textContent = item.text;
          btn.title = `${item.text} ${caption}`;
          btn.setAttribute("aria-label", `插入表情 ${caption}`);
        }

        const previewLabel = item.sticker ? caption : `${item.text} ${caption}`;
        btn.addEventListener("mouseenter", () => {
          if (preview) preview.textContent = previewLabel;
        });
        btn.addEventListener("focus", () => {
          if (preview) preview.textContent = previewLabel;
        });
        btn.addEventListener("click", event => {
          if (item.sticker) {
            if (!event.shiftKey && !input.value.trim() && onSendSticker && onSendSticker(item.text)) {
              recordRecent(item.text);
              close({ focusInput: true });
              return;
            }
            insertText(item.text);
            if (!event.shiftKey) {
              close({ focusInput: true });
            } else if (activeCategory === "recent") {
              renderGrid();
            }
            return;
          }
          insertText(item.text);
          if (event.shiftKey) {
            if (activeCategory === "recent") renderGrid();
          } else {
            close({ focusInput: true });
          }
        });
        grid.append(btn);
      }
    }

    function syncThemeStickerCategory(themeId = document.documentElement.dataset.fireflyTheme) {
      const category = THEME_STICKER_CATEGORY[themeId] || THEME_STICKER_CATEGORY.classic;
      lastTheme = themeId || "classic";
      if (!manuallyPickedCategory) {
        activeCategory = category;
      }
      if (isOpen) { renderTabs(); renderGrid(); }
    }

    window.addEventListener("firefly:theme-changed", event => {
      manuallyPickedCategory = false;
      syncThemeStickerCategory(event.detail?.fireflyTheme || document.documentElement.dataset.fireflyTheme);
    });
    syncThemeStickerCategory();

    function open() {
      if (isOpen) return;
      if (!manuallyPickedCategory && lastTheme !== (document.documentElement.dataset.fireflyTheme || "classic")) syncThemeStickerCategory();
      savedSelection = {
        start: input.selectionStart ?? input.value.length,
        end: input.selectionEnd ?? input.value.length,
        length: input.value.length,
      };
      if (activeCategory === "recent" && !recent.length) {
        activeCategory = "stickers";
      }
      isOpen = true;
      popover.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      if (preview) preview.textContent = "挑一个表情或贴图发给流萤";
      renderTabs();
      renderGrid();
      if (searchInput) {
        searchInput.value = "";
        searchInput.focus();
      }
    }

    function close({ focusInput = false } = {}) {
      if (!isOpen) return;
      isOpen = false;
      popover.hidden = true;
      trigger.setAttribute("aria-expanded", "false");
      if (searchInput) searchInput.value = "";
      if (focusInput) input.focus();
    }

    trigger.addEventListener("click", event => {
      event.stopPropagation();
      if (isOpen) {
        close({ focusInput: true });
      } else {
        open();
      }
    });

    if (closeBtn) {
      closeBtn.addEventListener("click", () => close({ focusInput: true }));
    }

    if (searchInput) {
      searchInput.addEventListener("input", () => {
        renderTabs();
        renderGrid();
      });
      searchInput.addEventListener("keydown", event => {
        if (event.key === "Escape") {
          event.preventDefault();
          close({ focusInput: true });
        }
      });
    }

    popover.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        event.preventDefault();
        close({ focusInput: true });
      }
    });

    document.addEventListener("pointerdown", event => {
      if (!isOpen) return;
      if (wrap.contains(event.target)) return;
      close();
    });

    document.addEventListener("keydown", event => {
      if (isOpen && event.key === "Escape") {
        event.preventDefault();
        close({ focusInput: true });
      }
    });

    function setMode(mode) {
      const visible = mode === "chat";
      wrap.hidden = !visible;
      if (!visible) close();
    }

    return {
      open,
      close,
      setMode,
      isOpen: () => isOpen,
    };
  }

  window.FireflyStickers = {
    list: ALL_STICKERS,
    get: id => STICKER_BY_ID.get(id) || null,
    parse: parseMessageSegments,
    renderContent: renderMessageContent,
    formatPreview: formatStickerPreview,
  };

  window.FireflyEmojiPicker = {
    init(options) {
      const instance = createEmojiPicker(options);
      window.FireflyEmojiPicker.instance = instance;
      return instance;
    },
    instance: null,
  };
})();
