"""Makes that people look for by name on eBay, each with the goods it is known for (for services/price_cuts.py).

A make's name alone says little, and it has to lead the title or be the post's own maker. "Sage" is a colour, a "Shark" is also a plush toy, "Ninja" a costume, "Citizen" a video game and "Dior" a
pair of shoes; an "AirPods Pro Case" is another firm's £3 case with an invented old price. So a make counts only beside a word for its own
goods, and never as a case, a strap, a spare part, a code, a returned one or something with a name engraved on it."""

from __future__ import annotations

import re

_F = re.IGNORECASE
_KNIVES = r"kni(?:fe|ves)|g[sf]?-?\d+|sai-?\d+"
_COFFEE = r"coffee|espresso|cappuccino|barista|grinder"
_SCENT = r"eau\s+de|edp|edt|parfum|perfume|cologne|fragrance|aftershave|extrait|body\s+(?:cr[eè]me|cream|lotion|oil|mist)|candle|diffuser|\d+\s?ml|sauvage|lipstick|palette|serum|moisturi[sz]er|magic\s+cream|gift\s+set|\d+(?:\.\d+)?\s?g|balm|blush(?:er)?|foundation|concealer|mascara|eye\s?shadow|lip\s+(?:kit|oil|gloss)|touche\s+[eé]clat"
_JEWEL = r"necklace|bracelet|bangle|earrings?|ring|pendant|charm|chain|brooch|studs|hoops?"
_WATCH = r"watch(?:es)?|chronograph|automatic|quartz|diver|eco-?drive|promaster|prx|seastar|prospex|presage|edifice|g-?shock|baby-?g|khaki\s+field|moonswatch"
_CHINA = r"mugs?|cups?|saucers?|tea\s?pots?|plates?|bowls?|vases?|jugs?|dinner(?:ware)?|tea\s+set|figur(?:e|ine)|platter|cake\s+stand|table\s?ware|paperweight|casserole|serving\s+dish"
_GLASS = r"crystal|votive|glass(?:es)?|vases?|decanter|tumblers?|flutes?|goblets?|bowl|lismore|carafe"
_AUDIO = r"head\s?phones?|ear\s?buds?|ear\s?phones?|buds|speakers?|sound\s?bar|headset|sub(?:woofer)?|turntable|amp(?:lifier)?"

# (the make, its goods). "" = everything it sells that is no case or part
_MAKES: tuple[tuple[str, str], ...] = (
    (r"yeti", r"rambler|hopper|daytrip|roadie|yonder|mug|bottle|tumbler|cup|flask|jug|cooler|lunch|bowl|growler|colster|loadout|camino|crossroads"),
    (r"stanley", r"quencher|ice\s?flow|flow\s?state|aero\s?light|legendary|bottle|trigger-?action|tumbler|flask|vacuum|mug|food\s+jar|growler|lunch|classic\s+(?:bottle|trigger|bowl)|adventure\s+(?:cooler|bowl|camp|cook)"),
    (r"hydro\s?flask|owala|chilly'?s|thermos", r"bottle|mug|tumbler|flask|cup|jug|cooler|lunch|food\s+jar|free\s?sip|\d+\s?(?:oz|ml)|\d(?:\.\d+)?\s?l"),
    (r"le\s+creuset|staub", r"casserole|cocotte|dish|pan|pot|kettle|skillet|grill|mugs?|bowls?|plates?|jug|teapot|marmite|wok|ramekins?|cafeti[eè]re|tagine|dutch|set"),
    (r"kitchen\s?aid", r"mixer|blender|processor|kettle|toaster|chopper|espresso|coffee|grinder|cookware|waffle"),
    (r"smeg", r"toaster|kettle|blender|mixer|coffee|espresso|juicer|frother|grinder|scales"),
    (r"nespresso", r"machine|vertuo|pixie|essenza|citiz|lattissima|aeroccino\s?\d?|creatista|inissia"),
    (r"sage(?!\s+(?:green|gr[ae]y|leaf|&|and)\b)", r"barista|espresso|coffee\s+(?:machine|maker|grinder)|grinder|bambino|oracle|creatista|juicer|pizzaiolo|milk\s+caf[eé]|smart\s+\w+|soft\s+top|the\s+(?!best|perfect|new)\w+|super\s+q|bre\w+|[bs][a-z]{2}\d{3}\w*|breville"),
    (r"de'?\s?longhi", rf"{_COFFEE}|dedica|magnifica|dinamica|eletta|la\s+specialista|kettle|toaster"),
    (r"moccamaster|aeropress|bialetti|la\s+pavoni", ""),
    (r"fellow|ember", r"kettle|stagg|grinder|ode|opus|carter|mug|cup"),
    (r"vitamix|magimix|nutribullet|kenwood", r"blender|processor|mixer|chopper|chef|kmix|cuisine|\d{3,4}|pro|explorian|ascent|bullet|juicer"),
    (r"tefal", r"ingenio|actifry|optigrill|jamie|cookware|pan\s+set|\d\s?-?\s?piece"),
    (r"global", r"g[sf]?-?\d+|sai\b.*|cook'?s\s+knife|knife\s+block|ikasu|ukon"),
    (r"w[uü]sthof|zwilling|robert\s+welch|shun|sabatier", _KNIVES + r"|cutlery|santoku|cleaver|pan"),
    (r"wedgwood|royal\s+(?:copenhagen|crown\s+derby|doulton|albert)|emma\s+bridgewater|villeroy\s*(?:&|and)\s*boch|spode|portmeirion|denby|burleigh|meissen|lladr[oó]|moorcroft|kosta\s+boda", _CHINA),
    (r"waterford|riedel|baccarat|lalique|dartington", _GLASS),
    (r"alessi|georg\s+jensen", r"kettle|juicer|squeezer|corkscrew|bowl|jug|vase|teapot|candle\s?holder|tray|cutlery|espresso|moka|decanter|ornament"),
    (r"dyson", r"airwrap|supersonic|air\s?strait|corrale|v\s?\d{1,2}[a-z]?|gen\s?5\w*|outsize|vacuum|ontrac|on\s?trac|zone|wash\s?g1|solarcycle|digital\s+slim|micro|cyclone|pencil\s?vac|hair\s?dryer|styler|straightener"),
    (r"shark", r"vacuum|flex\s?style|cryo\s?glow|speed\s?style|air\s?styler|steam|cordless|corded|wand\s?vac|stain\s?striker|hair\s?dryer|power\s?detect|facial|led\s+(?:face\s+)?mask|straightener|stratos|hydro\s?vac|carpet|fan|glossi|silki"),
    (r"ninja", r"creami|slushi|blender|foodi|air\s?fryer|thirsti|nutri|bullet|processor|kettle|coffee|luxe\s+caf[eé]|kni(?:fe|ves)|crispi|chopper|blast|cookware|\d\s?-?\s?piece|multi-?cooker|ice\s+cream|espresso|detect\s+(?:pro|kitchen|duo)|portable\s+blender|staysharp|zerostick|mixer"),
    (r"ghd", r"straightener|styler|platinum|gold|curve|curler|helios|chronos|duet|glide|hair\s?dryer|dryer|rise|unplugged|max|original|creative|wand|tong|flight|hot\s+(?:brush|air)"),
    (r"oral[\s-]?b", r"io\s?\d*|genius|smart\s?\d+|pro\s?\d+|electric\s+toothbrush"),
    (r"philips", r"sonicare|oneblade|lumea|hue|avent|shaver|series\s+\d{3,4}|latte\s?go|airfryer|toothbrush|ipl|bean\s+to\s+cup|coffee\s+machine|ep\d{4}"),
    (r"braun", r"series\s+\d|silk|ipl|pl\s?\d+|shaver|i-?expert|epilator|multiquick"),
    (r"foreo|nuface|currentbody|theragun|therabody|hyperice|slendertone|cloud\s+nine|babyliss", r"hypervolt|normatec|venom|abs\s?\d*|belt|hair\s?dryer|straightener|styler|luna|bear|ufo|issa|faq|trinity|mini|mask|led|laser|gun|elite|prime|pro|relief|wave|jetboots|iron|wand|curling|device|airshot|smartgoggles"),
    (r"bose|sonos|sennheiser|jbl|bang\s*(?:&|and)\s*olufsen|b\s?&\s?o|bowers\s*(?:&|and)\s*wilkins|audio-?technica|shure|soundcore", _AUDIO + r"|quietcomfort|qc\s?\d*|sound\s?link|beam|arc|era\s+\d+|move|roam|ray|momentum|hd\s?\d+|flip|charge|clip|xtreme|boombox|tune|live|accentum|beo\w+|px[78]\S*|pi[678]|at[a-z]*-\w+|lp\d+|sm\d+\w*|mv\d+\w*|ultra"),
    (r"marshall", _AUDIO + r"|acton|stanmore|woburn|emberton|kilburn|willen|middleton|tufton|major|minor|monitor|motif|heston|mode|bromley"),
    (r"beats", r"studio|solo|pill|fit\s+pro|powerbeats|flex|" + _AUDIO),
    (r"sony", _AUDIO + r"|wh-?\w+|wf-?\w+|linkbuds|inzone|ult|srs|playstation|ps5|dualsense|alpha|zv-?\w+|camera|walkman"),
    (r"garmin", r"watch|smart\s?watch|fenix|forerunner|venu|instinct|epix|vivo\w+|lily|approach|edge\s+\d+\w*|bike\s+computer|enduro|tactix|descent|inreach|etrex|marq|index|dash\s?cam|bounce"),
    (r"fitbit", r"charge\s+\d|versa|sense|inspire|luxe|ace|tracker|smart\s?watch"),
    (r"gopro|dji|insta360", r"hero\s?\w*|max|camera|drone|osmo|mini\s+\d\w*|air\s+\d\w*|mavic|neo|flip|avata|mic|rs\s?\d|pocket|action|one|x\d|link|ace|go\s?\d"),
    (r"kindle", r"paperwhite|scribe|oasis|colou?rsoft|kids|e-?reader|\d+\s?gb"),
    (r"apple", r"air\s?pods?|watch|iphone|pencil|air\s?tags?|magic|ipad|home\s?pod|tv\s+4k|mac\w*|mag\s?safe|\d+w"),
    (r"air\s?pods?", r"pro|max|\d|gen(?:eration)?|\(.*gen.*\)"),
    (r"logitech|razer|steelseries|corsair|hyperx|turtle\s+beach|elgato|8bitdo|backbone", r"mouse|mice|keyboard|headset|webcam|wheel|speakers?|controller|stream\s+deck|mic(?:rophone)?|capture|trackball|combo|headphones?|earbuds|g\s?\d{2,3}\w*|mx\s+\w+|brio|arctis|blackshark|deathadder|viper|basilisk|kraken|light|cloud|one|void|virtuoso|k\d+"),
    (r"switch\s*2?", r"console|oled|lite|\d+\s?gb"),  # "Switch Pro Controller Wireless Gamepad RGB" is anybody's
    (r"nintendo", r"console|oled|lite|pro\s+controller|joy-?con|controller|alarmo|labo|gamecube\s+controller|camera|bundle|\d+\s?gb"),
    (r"playstation|ps5|ps\s?vr2?|dualsense", r"console|dualsense|portal|pulse|camera|disc\s+drive|edition|vr2?|slim|access\s+controller|sense\s+controller|wireless\s+controller"),
    (r"xbox", r"console|(?<!gaming )controller|(?:wireless|stereo)\s+headset|series\s+[xs](?!\s*[|/&])|elite|adaptive"),
    (r"meta|oculus", r"quest"),
    (r"ring(?!\s+(?:light|binder|size))|blink|eufy|arlo", r"(?:video\s+)?doorbell|camera|cam|indoor|outdoor|chime|alarm"),
    (r"astro|focusrite|sandisk|crucial|western\s+digital|wd[\s_]?(?:black|blue|red|my)?|seagate|roku|owlet|elvie|tommee\s+tippee|neom|tile", r"a\d{2}|headset|scarlett|ssd|hdd|hard\s+drive|nvme|passport|\d\s?tb|micro\s?sd\w*|sdxc|streaming|doorbell|camera|monitor|dream|pump|stride|perfect\s+prep|pod|candle|\d\s?-?\s?pack"),
    (r"amd|intel", r"ryzen|core\s+(?:ultra|i\d)|processor"),
    (r"barbie|mattel|nerf|transformers|vtech", r"dream\s?house|signature|camper|elite|ultra|pro\s+gelfire|mythic|leader|voyager|commander|masterpiece|studio\s+series|kidizoom|smartwatch|doll|blaster|toot-?toot"),
    (r"lego|duplo", r"(?!20[12]\d)\d{4,6}|building\s+(?:set|kit|toy)"),
    (r"playmobil|sylvanian\s+families|jellycat|pop\s?mart|labubu|warhammer|games\s+workshop|tamagotchi|toniebox|tonies|yoto|steiff", ""),
    (r"hornby|scalextric", r"train|set|gauge|loco\w*|coach|dcc|r\d{3,}|c\d{4}|car|spark|digital"),
    (r"hot\s+wheels", r"garage|track|set|pack|premium|car|city|monster|rc|mario\s+kart|loop|playset|elite|ferrari|gift"),
    (r"funko", r"pop|figure|soda|deluxe|bitty"),
    (r"jo\s+malone(?:\s+london)?|diptyque|byredo|le\s+labo|tom\s+ford|creed|chanel|dior|penhaligon'?s|maison\s+(?:margiela|francis\s+kurkdjian)|aesop|charlotte\s+tilbury|ysl|yves\s+saint\s+laurent|(?:giorgio\s+|emporio\s+)?armani|jean\s+paul\s+gaultier|"
     r"(?:paco\s+)?rabanne|herm[eè]s|gucci|versace|viktor\s*(?:&|and)\s*rolf|lanc[oô]me|prada|parfums\s+de\s+marly|kilian|acqua\s+di\s+parma|amouage|xerjoff|initio|est[eé]e\s+lauder|la\s+mer|augustinus\s+bader|skinceuticals|drunk\s+elephant|burberry|"
     r"givenchy|carolina\s+herrera|marc\s+jacobs|valentino|mugler|thierry\s+mugler|dolce\s*(?:&|and)\s*gabbana|(?:hugo\s+)?boss|calvin\s+klein|ralph\s+lauren|narciso\s+rodriguez|issey\s+miyake|molton\s+brown|rituals|elemis|clarins|clinique|mac\s+cosmetics|nars|huda\s+beauty|urban\s+decay|benefit\s+cosmetics|bobbi\s+brown|liz\s+earle|too\s+faced|rare\s+beauty|fenty\s+beauty", _SCENT),
    (r"ultimate\s+ears|r[oø]de|blue\s+yeti|roberts", _AUDIO + r"|(?:wonder|mega|hyper|epic)?boom|mic(?:rophone)?s?|radio|revival|nt\S*\d*|wireless\s+(?:go|pro|me)"),
    (r"revlon|remington", r"one-?step|hair\s?dryer|straighteners?|curl\w*|volumi[sz]er|hydraluxe|proluxe"),
    (r"dualit", r"toaster|kettle|coffee|espresso|frother"),
    (r"joseph\s+joseph", r"nest|elevate|index|knife\s+(?:block|set)"),
    (r"lsa(?:\s+international)?", _GLASS),
    (r"squishmallows?", r"plush|\d+(?:\.\d)?\s?-?\s?(?:inch|cm|\")"),
    (r"makita|dewalt|milwaukee|bosch\s+professional|festool|stanley\s+fatmax", r"drill|driver|saw|jigsaw|circular|router|sander|planer|grinder|batter(?:y|ies)|combi|impact|multi-?tool|radio|nailer|\d+(?:\.\d)?\s?v|m1[28]\b|laser|blower|vacuum|bit\s+set|socket\s+set|tstak|toughsystem|packout|makpac|kit|mechanic'?s?\s+tool\s+set"),
    (r"leatherman|victorinox|knipex|wera|gerber", r"multi-?tool|wave|surge|signal|skeletool|free|wingman|charge|rebar|kni(?:fe|ves)|swiss|huntsman|classic|watch|pliers|cobra|cutter|wrench|screwdriver|kraftform|\d+\s?-?\s?(?:piece|pc)\s+set|tool-?check|zyklop|spartan|climber"),
    (r"ray[\s-]?ban|oakley", r"sunglasses|glasses|goggles?|aviator|wayfarer|clubmaster|holbrook|radar|meta|round\s+metal|eyewear|spectacles"),
    (r"casio|g[\s-]?shock|seiko|citizen|tissot|hamilton|swatch|timex|bulova|longines|tag\s+heuer|fossil", _WATCH + r"|[a-z]{1,4}-[a-z]*\d\w*(?:-\w+)?|[a-z]{1,3}\d{2,4}[a-z]+-\d\w*|calculator|keyboard|digital\s+piano|privia"),
    (r"mont\s?blanc|lamy|parker|waterman|kaweco", r"pen|pens|ballpoint|fountain|rollerball|pencil|safari|explorer|legend|starwalker|meisterst\w+"),
    (r"monica\s+vinader|missoma|astrid\s*(?:&|and)\s*miyu|pandora|vivienne\s+westwood|thomas\s+sabo|links\s+of\s+london|annoushka", _JEWEL),
    (r"swarovski", _JEWEL + r"|figurine|ornament|watch|matrix|infinity|dextera|millenia|bird|bear|swan"),
    (r"instax|polaroid|fujifilm", r"mini|wide|square|camera|now|go|printer|link|evo|film|pal"),
    (r"anker|belkin", r"power\s?bank|charger|\d+\s?mah|\d+\s?w|solix|powerconf|nebula|boost\s?charge|station|prime|maggo"),
    (r"texas\s+instruments", r"ti-?\d+\w*"),
    (r"samsung", r"buds\w*|galaxy\s+(?:watch|buds|ring|tab|smart\s?tag|[asz]\s?\d+|z\s+f\w+)\w*|evo\s+\w+|micro\s?sd\w*|t[79]\b|9\d0\s+(?:pro|evo)|ssd|smart\s?tag\w*"),
    (r"google", r"pixel\s+(?:buds|watch|tablet|\d+a?)|nest|chromecast"),
    (r"amazon", r"kindle|echo|fire\s+tv|eero|blink"),
    (r"fire\s+tv", r"stick|cube"),
    (r"wahl|andis|manscaped", r"clippers?|trimmer|shaver|magic\s+clip"),
    (r"k[aä]rcher|dremel|cricut|bosch\s+ixo|ooni|shokz|yankee\s+candle", r"window\s+vac\w*|wv\s?\d\w*|steam|multi-?tool|\d{4}(?:-\S+)?|joy|explore|maker|venture|screwdriver|set|cordless|pizza|koda|karu|fyra|volt|openrun|openfit|openswim|headphones?|jar|candle"),
    (r"zippo", r"lighter|hand\s+warmer"),
)
_ROWS = tuple((re.compile(rf"(?<![\w-])(?:{make})(?![\w-]*\w)", _F), re.compile(rf"(?<!\w)(?:{goods})(?!\w)", _F) if goods else None) for make, goods in _MAKES)
_ANY_MAKER = tuple(re.compile(rf"(?:{make})(?:\s+(?:london|uk|toys|store|official))?", _F) for make, _ in _MAKES)

# What may stand before the make. Anything else is another maker or a thing for it: "Swan Kettle Sage Green", "OtterBox Apple Watch Case", "HDMI Switch"
_LEAD_RE = re.compile(r"\W*(?:(?:brand\s+new|new|the|genuine|official|original|(?:limited|special)\s+edition|amazon|bandai|mattel|hasbro|sony|microsoft|google|fujifilm|giorgio|emporio|hugo|philips|mens|men's|ladies'?|women'?s|unisex|kids'?|"
                      r"\d+(?:\.\d+)?\s?(?:cm|mm|ml|cl|l|oz|inch|gb|tb)|(?:19)?50'?s(?:\s+retro)?(?:\s+style)?|retro|set\s+of\s+\d+|pair\s+of)\W+){0,4}", _F)

# Said about a machine, or of what comes along with it, and not what is for sale: "with 4 Replacement Heads", "up to 20 Hours", "compatible with PS5"
_BESIDE_RE = re.compile(r"\s(?:with|w/|incl\.?|including|includes|(?<=, )plus|featuring|feat\.?|\+(?=\s)|up\s+to(?!\s*(?:£|\d+\s?%))|(?:is\s+)?(?:compatible|works?)\s+with|for\s+up\s+to)\s.*$|\b(?:at|from|@)\s+boots\b|\bboots\s+exclusive\b|"
                        r"[+(-]\s*(?:£?\d+%?\s*(?:off\s+)?)?vouchers?\b.*$|\s-\s*voucher\s+price", _F)
# A word for a part inside the name of the thing itself
_OWN_NAME_RE = re.compile(
    r"\b(?:stand|hand)\s+mixers?\b|\bremote\s+player\b|\bbattery\s+(?:video\s+)?doorbell\b|\b(?:reed|oil|pod|home|fragrance|electronic)\s+diffusers?\b|\bnight\s+repair\b|\brepair\s+(?:serum|cream)\b|\bskin\s+led\b|\bgold[\s-]frame\b|\bcolor\s*&\s*frame\b|"
    r"\b(?:body|bare\s+unit)\s+only\b|\b(?:belkin|anker|apple|magsafe|soundcore)\b.*\b(?:wireless\s+|power\s+|wall\s+)?(?:chargers?|adapters?)\b|\brefillable\b|\b(?:tool|storage)\s+box\s+set\b|\bcard\s+holder\b|\bfor\s+(?:face|men|women|her|him|kids|greatness)\b|"
    r"\b(?:strap|bracelet)\s+watch(?:es)?\b|\b(?:steel|titanium|slate|gold|silver)\s+bezel\b|\b(?:tool|skin)\s+only\b|\bby\s+(?:krups|magimix|de'?\s?longhi)\b|\b(?:bath\s*(?:&|and)\s*)?shower\s+gel\b(?=.*\bgift\s+set\b)|\bcharging\s+grip\b|\bcombi\s+drill\s+kit\b|\bpump\s+espresso\b|\bfilter\s+coffee\b|\bhair\s+wrap\b|\btrigger-?\s?action\b|\bsmart\s+oven\b|\bgift\s+box\b|\b(?:toilette|parfum|cologne|edt|edp|\d+\s?ml|natural|perfume)\s+spray\b|\bspray\s+\d+\s?ml\b|"
    r"\b(?:alumini?um|titanium|stainless\s+steel|steel|ceramic)\s+case\b(?!\s+cover)|\b(?:mug|tumbler|bottle)\s+(?!replacement|spare)(?!cap|chug|straw)\S+.*\blid\b|\bpink\s+travel\s+case\b|\b(?:hot|styling|air|rotating)\s+brush\b|\b(?:babyliss|revlon|remington)\b.*\b(?:round|volumi[sz]ing)\s+brush\b", _F)
# For a make's machine, or made by somebody else for it
_PART_RE = re.compile(
    r"\b(?:cases?|covers?|pouch(?:es)?|sleeves?|skins?|decals?|wraps?|shells?|(?:watch|wrist)?bands?|straps?|holders?|holsters?|stands?|mounts?|brackets?|hooks?|(?:charging\s+)?docks?|docking|ear\s?(?:pads?|tips?|cushions?|hooks?)|"
    r"headbands?|(?:usb\s+|charging\s+|charger\s+|power\s+|lightning\s+)?(?:cables?|leads?|cords?)|adapt[eo]rs?|(?:battery|wall|car|travel|replacement|wireless|usb|magnetic|power)\s+chargers?|chargers?\s+(?:for|compatible|\d)|(?:watch|phone)\s+chargers?|grips?|protectors?|key\s?rings?|key\s?chains?|lanyards?|"
    r"magnets?|mag\s?slider|lids?|(?:straw|chug|bottle|hotshot)\s+caps?|caps?\s+(?:\d|for|pack|replacement)|handles?|boots?|bumper|slings?|repair|bearings?|frame|tools?\s+(?:kit\s+)?for|(?:replacement|spare)s?|spares|refills?|\w*filters?|hoses?|warmers?|tubs?|pints|straws|barrels|(?:paddle|cleaning|detangling|smoothing|bottle|crevice|round|volumi[sz]ing)\s+brush|crevice|comb|concentrator|charging\s+base|(?:palm|wrist)\s+rest|(?:mouse|desk|play)\s?mat|mouse\s?pad|selfie\s+stick|lens\s+(?:guard|cap|protector|cover)s?|(?:coffee|espresso)\s+(?:pods?|beans|capsules)|pods\s+\d+|beans|syrup|(?:glass|mixer|mixing)\s+bowl|blender\s+(?:cup|jug|bottle|jar)s?|pasta\s+(?:roller|cutter|press)|roller\s+set|slicer|grater|attachments?|container|canister|maker\s+bowl|grill\s+pan|fryer\s+basket|wand\s+tube|face\s?plates?|cooling\s+fan|controller\s+chargers?|charging\s+station|nails|(?:cutting|grinding|sanding|grinder)\s+discs?|(?:smart|permanent|removable)\s+vinyl|iron-?on|machine\s+mat|coffees|sanding\s+sheets|(?:sander|grinder|saw)\s+discs?|crisper\s+plate|assembly|floor\s?head|steering\s+wheel(?=.*\bjoy|\s+\d)|insert\s+cards|photos|sheath|floaty|camera\s+bag|facial\s+interface|(?:charge|versa|sense|inspire)\s+\d+\s+charger|quink|ink\s+(?:bottles?|\d)|glass\s+cleaner|omnibus|novel|solar\s+(?:charger|panel)|(?:milanese|trail|sport|solo|braided|alpine|mesh|woven|leather)\s+(?:\w+\s+)?loops?|\w*folio|deodorant|shower\s+gel|body\s+wash|hand\s+(?:wash|cream)|hard\s?(?:cover|back)|annual(?!\s+edition)|torch|lunch\s+set|charging\s+clip|(?:screen\s+)?films?(?!\s+camera)|extension\s+wand|dust\s?bin|(?:cleaner|motor)\s?head|motori[sz]ed\s+tool|(?:finishing|crevice|pet|multi)\s+tool(?=.*\bshark|$)|stain\s+remover|formula|tray\s+set|loaf\s+pan|skewers?|beaters?|(?:pouring|breast)\s+shield|(?:steel|spare)\s+bowl|(?:personal|pro|tall|nutri)\s+cup|knock\s+box|tamper|milk\s+(?:jug|container)|(?:espresso|coffee|latte)\s+(?:glasses|cups)|ground\s+coffee|coffee\s+x\s?\d+|gasket|x\d+$|cleanser|charm\s+set|carry\s+loop|caddy|(?:mini\s+)?tripod|(?:wide-?angle|macro|nd)\s+lens|s\s?pen|racket|album|frames|soap|(?:stress\s+)?ball(?=\s*$)|cookie\s+cutter|blu-?ray|dvd|foam|greeting\s+card|fake|smoother|oval\s+brush|birthday|water\s+gun|acrylic|lighting|porta\s?filters?|plunger|seals?|barrel|pads?|liners?|heads|charger\s+base|teats?|soothers?|cassettes?|grilles?|propellers?|tips|skates|(?:kitty|cat)\s+ears|bungee|snuffer|bezel|(?:watch|bracelet)\s+links?|link\s+remover|movement|sizer|safety\s+chain|arbou?r|bits?\s+set|(?:drill|screwdriver)\s+bits?|napkins|party|dice|standee|outfits?|clothes|toy(?=\s+(?:cordless|vacuum|hair|kitchen|by))|casdon|by\s+\w+\s+\w+$|portable\s+mirror|trimmer\s+head|brush\s+cutter|nozzles?|attachments?|"
    r"diffusers?|(?:brush|toothbrush|shaver|shaving|blade)\s?heads?|brush\s?bars?|roller\s?(?:head|bar|brush)|(?:replacement\s+)?blades?|foils?|remote|clicker|thumb\s?sticks?|joysticks?|buttons?|triggers?|stickers?|cleaning|cleaner\s+(?:kit|solution)|descal\w+|limescale|"
    r"accessor(?:y|ies)|\d+[\s-]?in[\s-]?1\s+(?:kit|set)|parts?|water\s+tank|drip\s+tray|carafe\s+only|pods?\s+(?:holder|pack)|capsules?|vacuum\s+bags?|dust\s?bags?|(?:travel|carry(?:ing)?|storage|gift|tote|cool|shoulder|accessory)\s+(?:bags?|case|box)|storage|organi[sz]er|rack|"
    r"box\s+only|empty|dummy|display|(?:\w+\s?)?book|paperback|wall\s+clock|clock|board\s+game|advent\s+calendar|citadel|collar|bath\s+oil|mouthwash|hole\s?saw\s+kit|light\s+(?:kit|set)|guide|magazine|poster|print|calendar\s+refill|sheets?|cartridges?|fuses?|bulb\s+holder|charging\s+(?:station|case|stand|pad)|ice\s+pack|silicone|tempered|compatible|third\s+party|generic|style\s+(?:case|cover)|rhinestones?|flat\s?back|beads|"
    r"heat\s+protect\w*|spray|shampoo|conditioner|detergent|solution|tablets\s+\d|coasters?|tea\s+towel|apron|oven\s+gloves?|utensils?|peeler|spatula|whisk|scoop|trivet|jewellery\s+(?:box|dish))\b|\b(?:for|fits)\s+(?:the\s+|your\s+|a\s+)?\w|\bonly\b|\bkit\s+for\b", _F)
_TOOL_BATTERY_RE = re.compile(r"\bbatter(?:y|ies)\b(?!\s+(?:video|doorbell|powered|operated))", _F)
# Goods where one of those words belongs to the thing itself
_WHOLE_WATCH_RE = re.compile(r"\bwatch\b.*\b(?:gps|cellular)\b|\bapple\s+watch\b.*\b(?:alumini?um|titanium|stainless\s+steel)\s+case\b(?!\s+cover)|"
                             r"\b(?:chronograph|automatic|quartz|eco-?drive)\b(?!.*\b(?:straps?|bands?)\b\s*(?:\d|for|only|$))(?!\s+(?:straps?|bands?|bezel|links?|movement|clock))", _F)
_HEADS_RE = re.compile(r"\binstax\b(?!.*\b(?:camera|printer|link|evo|mini\s+\d{2}|wide\s+\d{3})\b).*\b(?:film|shots?|twin\s+pack)\b|\b(?:oral[\s-]?b|sonicare|oneblade)\b(?!.*\belectric\s+(?:tooth|shav)).*(?:\b\d+[\s-]?(?:pack|pk|x)\b|\bpack\s+of\s+\d+)|\bfitbit\b.*\bbracelet\b|\bnespresso\b.*\bmugs?\b", _F)
# With a toy's or a console's name on it, and not the toy
_MERCH_RE = re.compile(r"\b(?:mugs?|cups?|coasters?|lunch|bottles?|torch|(?:night\s?)?lights?|lamps?|stationery|pencil|stickers?|party|wrapping|cards?|umbrella|alarm\s+clock|money\s+box|key\s?rings?|cushion|poster|sign|jigsaw|puzzle|socks|headphones(?=.*\bkids)|"
                       r"(?<=kids )headphones|colou?ring|activity|sketch|notebook|diary|bag)\b", _F)
_NAME_ON_IT_RE = re.compile(r"\b(?:lego|playmobil|sylvanian|funko|hot\s+wheels|playstation|xbox|nintendo|warhammer|squishmallows?)\b", _F)
_HARDWARE_RE = re.compile(r"\b(?:console|controller|head\s?set|ear\s?buds|headphones?|camera|dualsense|portal|pulse|joy-?con|disc\s+drive|alarmo|labo|oled|switch\s+lite|bundle|wheel|mouse|keyboard|speaker|\d+\s?(?:gb|tb)|vr2?)\b", _F)
_PLATFORM_RE = re.compile(r"\b(?:ps[345]|playstation\s*[345]?|xbox|nintendo|switch(?:\s*2)?|pc)\b", _F)
_TOY_RE = re.compile(r"\b(?:lego|duplo|playmobil|sylvanian|jellycat|funko|hot\s+wheels|squishmallows?|warhammer|pop\s?mart|labubu|steiff)\b", _F)

_SET_NUMBER_RE = re.compile(r"(?<!for )\b\d{5}\b")
_FOR_A_CHILD_RE = re.compile(r"\b(?:adidas|nike|kids|toddler|wooden|ride[\s-]?on|gaming\s+table|bed(?:ding|room)?|duvet|bike\s+\d+|climbing|costume|onesie|t-?shirt|pyjamas?|socks|backpack|towel|curtains?|rug|lamp)\b", _F)
# Nothing one can sell on as new and post, whatever the make. Also asked where the price is a real one
_NO_GOODS_RE = re.compile(
    # nothing to post
    r"\b(?:membership|subscription|wallet|top[\s-]?up|e?shop\s+(?:credit|card)|(?:store|account|game)\s+credit|credit|psn|(?:network|gift|e-?gift|game)\s?cards?|gift\s?cards?|vouchers?|unlimited\s+\d+\s+month|live\s+gold|game\s+pass|season\s+pass|(?:premium|plus|prime|gold)\s+\d+\s+months?|"
    r"\d+[\s-]?(?:months?|years?)\s+(?:membership|plan|sub\w*|licen[cs]e)|\d\s+user|care\s+(?:refresh|plan|\+)|apple\s?care\w*|annual\s+plan|licen[cs]e|(?:online|training|video)\s+course|cloud\s+essentials|software|digital\s+(?:code|download|copy|version|key)|"
    r"download(?:\s+code)?|activation|(?:cd|game|steam|uk|eu|global|digital)\)?\s+key|e-?book|dlc|tickets?|"
    # not new, or not first quality
    r"graded|grade\s+[abc]\d?|[abc]\d?[\s-]grade|a1\s+condition|(?:very\s+)?good\s+condition|excellent\s+condition|customer\s+returns?|returned|b[\s-]?stock|ex[\s-]?(?:demo|display|hire|lease)\w*|display\s+model|damaged|dented|as\s+new|like\s+new|restored|(?:shop[\s-]?)?soiled|broken\s+seal|demo\s+(?:model|unit)|open(?:ed)?[\s-]+box|no\s+mini\s?fig\w*|psa\s*\d+|slab|(?<![\d.])[12](?:\.\d+)?\s?ml|vial|hoodie|sweatshirt|joggers|pyjamas|tee(?=.*\bsize\b)|single$|discontinued|"
    r"second(?:s|\s+quality|\s+hand)|imperfect|refurb\w*|renewed|re-?conditioned|unboxed|no\s+box|warehouse|pre-?\s?(?:owned|loved)|used|testers?|samples?|"
    # no single product
    r"clearance|outlet|deals|selected|(?:prices?|now|sale|glasses|sets?)\s+from|from\s+£|\d\s+for\s+\d|assorted\s+styles?|buy\s+(?:one|1|two|2)|bogof?|half\s+price|entire\s+range|whole\s+range|sale(?!\w)|\d+%\s+off|up\s+to\s+(?:£|\d+\s?%)|"
    # nobody else's name
    r"personali[sz]ed|engraved|monogram\w*|custom\s+name|your\s+name|bespoke)\b|[-–(|:,]\s*(?:digital|\w+\s+key)\s*\)?\s*$|\b(?:ps[45]|xbox[\w\s|]*|switch|pc)\s*(?:\([^)]*\)\s*)?key\b|£\d+\s+(?:nintendo|playstation|xbox|wallet|eshop)", _F)
# Said of the thing itself even after "with": its state, a name on it, a contract
_ANYWHERE_RE = re.compile(
    r"\b(?:graded|grade\s+[abc]|refurb\w*|renewed|pre-?\s?(?:owned|loved)|ex[\s-]?(?:demo|display|hire|lease|rental)\w*|incomplete|damaged|open(?:ed)?[\s-]+box|personali[sz]ed|engrav(?:ed|ing)|monogram\w*|custom\s+name|"
    r"contract|upfront|(?:a|per|/)\s*month|\d+\s?pm|pcm|\d+\s?gb\s+data|rental|trade[\s-]?in|save\s+on|when\s+you\s+(?:spend|buy)|restock\s+at)\b|\bcare\+|\bworth\s+£|\bremanufactured\b|(?<!dual )(?<!nano )\be?sim\s+(?:only|plan|card|£|\d)|\b\d+\s+months?\s+£|\bunlimited\s+data\b|\bring\s+light\b|\bthe\s+movie\s*$|\b(?:hockey|football)\s+(?:mug|cup)\b|[-–(,]\s*(?:excellent|(?:very\s+)?good|fair|pristine)\s*\)?\s*$", _F)
_WORN_RE = re.compile(
    r"\b(?:trainers?|sneakers?|boots?|booties|shoes?|sandals?|sliders?|slides|slippers?|loafers?|(?<!breast )(?<!water )(?<!air )(?<!elvie )pumps?(?!\s+espresso)|mules?|flats|brogues?|(?<!crown )derby|oxfords?|espadrilles?|clogs?|heels?|moccasins?|chukka|wellies|wellingtons|knit(?:wear|ted)?|suits?|pyjamas?|briefs|boxers?|trunks|"
    r"(?:over|under|t-?|sweat|polo\s+)?shirts?|tee|hood(?:ie|ed)s?|(?<!dream )socks?|jackets?|coats?|gilets?|trousers|jeans|shorts|leggings|joggers|dress(?:es)?|skirts?|robes?|kimono|lingerie|bras?|scar(?:f|ves)|beanies?|hats?|(?:base)?ball\s+caps?|gloves?|mitts?|belts?|"
    r"jumpers?|cardigans?|jerseys?|onesies?|costumes?|fancy\s+dress|swim\w*|bikinis?|bedding|duvets?|curtains?|towels?|blankets?|cushions?|pillows?(?!\s+talk)|throw|rugs?|wallpaper|paint|emulsion|backpacks?|handbags?|tote|purse|umbrella)\b", _F)
_BIG_RE = re.compile(
    r"\b(?:bed|bunk|bikes?(?!\s+computer)|bicycle|ride[\s-]?on|scooters?|tables?|chairs?|sofa|wardrobe|climbing\s+frame|playhouse|(?<!dutch )(?<!french )(?<!smart )oven(?!\s*(?:dish|proof|safe|to))|hob|cooker(?!\w)|(?:cooker|range\s+master)\s+hood|hood\s+\d+cm|fridge\w*|freezer|wine\s+cooler|dish\s?washer|"
    r"washing\s+machine|tumble\s+dryer|tundra|hard\s+cooler|tower\s+fan|bbq|barbecue|smoker|mattress|corner\s+unit|table\s+lamp|mirror|tv\s+unit|desk)\b", _F)


# "Razer Kraken Headset for PS5, PC and Xbox": what a gaming make's own thing plugs into. After any other make "for" still means a part or a case
_PLUGS_IN_RE = re.compile(r"\bfor\s+(?:the\s+|sony\s+|microsoft\s+)?(?:playstation|ps[345]|xbox|nintendo|switch|pc|mac|iphone|android|mobile|gaming)\b.*$", _F)
_PLUGGED_RE = re.compile(r"\b(?:logitech|razer|steelseries|corsair|hyperx|turtle\s+beach|elgato|8bitdo|backbone|astro|sandisk|crucial|western\s+digital|wd|seagate|samsung|sony|dualsense|xbox|playstation|jbl|sennheiser|bose)\b", _F)
# "£24.99 Boots", "(Boots)": the chemist's
_BOOTS_THE_SHOP_RE = re.compile(r"(?:£\d[\d.,]*\s*|[(\[]\s*)boots(?:\.com)?\s*[)\]]?\s*$", _F)
# "Stanley Dupe", "Jellycat Style", "Tom Ford Inspired"
_COPY_RE = re.compile(r"\s*(?:\w+\s+){0,2}?(?:dupe|inspired|replica|look-?alike|alternative)\b|[\s-]+(?:style|type)\b", _F)


def clean(title: str) -> str:
    """ "Sony® WH-1000XM5", "Penhaligon’s" -> as one types them."""
    return re.sub(r"\s{2,}", " ", re.sub(r"[®™©]|\((?:r|tm)\)", " ", (title or "").replace("’", "'").replace("‘", "'").replace("`", "'"), flags=_F)).strip()


def no_goods(title: str) -> str:
    """Why it is nothing to buy several of and sell on, or "": a code, a returned one, a sale, one with a name on it, clothes, a bed."""
    title = clean(title)
    said = _BESIDE_RE.sub("", _BOOTS_THE_SHOP_RE.sub("", title))
    if m := _ANYWHERE_RE.search(title) or _NO_GOODS_RE.search(said):
        return m.group(0)
    if _TOY_RE.search(said) and (_SET_NUMBER_RE.search(said) or not _FOR_A_CHILD_RE.search(said)):
        return ""  # Puss in Boots, a bear in slippers, a police bike
    return m.group(0) if (m := _WORN_RE.search(said) or _BIG_RE.search(said)) else ""


def is_wanted(title: str, maker: str = "") -> bool:
    """A make people look for by name, with a word for its own goods, and the thing itself: no case for it, no part of it, no old game."""
    title = _BOOTS_THE_SHOP_RE.sub("", clean(title))
    said = _BESIDE_RE.sub("", title)
    if no_goods(title) or re.search(r"\b(?:dupe|impression\s+of|inspired\s+by|alternative\s+to|replica)\b", title, _F):
        return False
    if _PLATFORM_RE.search(said) and not _HARDWARE_RE.search(title):
        return False  # a game falls for good after its launch: what it once cost says nothing
    maker = clean(maker)
    for n, (make, goods) in enumerate(_ROWS):
        found = next((m for m in make.finditer(said) if _LEAD_RE.fullmatch(said[:m.start()]) and not _COPY_RE.match(said[m.end():])), None)
        if found is None and not (maker and _ANY_MAKER[n].fullmatch(maker)):
            continue
        rest = said[:found.start()] + " " + said[found.end():] if found is not None else said
        if goods is not None and not goods.search(rest):
            continue
        bare = _OWN_NAME_RE.sub(" ", _PLUGS_IN_RE.sub("", said) if found is not None and _PLUGGED_RE.fullmatch(found.group(0)) else said)
        part = _PART_RE.search(bare) or _HEADS_RE.search(bare) or (_MERCH_RE.search(bare) if _NAME_ON_IT_RE.search(said) and not _SET_NUMBER_RE.search(said) else None) or (_TOOL_BATTERY_RE.search(bare) if goods is None or "batter" not in goods.pattern else None)
        if part is not None and _TOY_RE.search(said) and re.fullmatch(r"boots?|frame|magnets?|bits?", part.group(0), _F):
            part = None  # Puss in Boots
        if part is None or _WHOLE_WATCH_RE.search(said) and not re.search(r"\bonly\b|\breplacement\b|\bfor\s|\bclock\b|\bmovement\b|\brepair\b", said, _F) or _TOY_RE.search(said) and _SET_NUMBER_RE.search(said) and not re.search(r"\b(?:light(?:ing)?\s+(?:kit|set)|display|acrylic|annual|led)\b", said, _F):
            return True
    return False
