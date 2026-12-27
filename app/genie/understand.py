"""Read the facts out of a message with plain rules: numbers, diet, allergens, dish words, intent.

Why not leave this to the LLM? Because a model can forget "no peanuts" on turn five.
What this file finds is stored as order limits and enforced by the server, whichever brain is used.
"""
import re
from dataclasses import dataclass, field

from .. import catalog

# --- Hinglish -> English, applied before anything else --------------------------------------
_HINGLISH = [
    # Speech recognition spells Hindi many ways: tikha, thika, tika. "tikka" (the dish) must not match.
    (r"\b(th?(ee|i)kh?[ai]|chatpata|mirchi wala)\b", "spicy"),
    (r"\b(meetha|mithai|meethi cheez)\b", "dessert"),
    (r"\b(halka|halki)\b", "light"),
    (r"\b(shakahari)\b", "vegetarian"),
    (r"\bm(oo|u)ng ?(f|ph)al(i|ee)\b", "peanut"),
    (r"\b(doodh)\b", "dairy"), (r"\b(anda|ande)\b", "egg"), (r"\b(jhinga)\b", "prawn"),
    (r"\b(murga|murgi)\b", "chicken"),
    (r"\b(jaldi)\b", "fast"), (r"\b(sasta|saste)\b", "cheap"),
    (r"\b(ke and[ae]r|se kam|tak)\b", " max "),
    (r"\b(bina)\b", "without"), (r"\b(nahi|nahin|nahee|nai|mat)\b", "nahi"),
    (r"\b(hata do|hatao|nikal do)\b", "remove"), (r"\b(badal do|badlo|ki jagah)\b", "swap"),
    (r"\b(ek)\b", "1"), (r"\b(teen)\b", "3"), (r"\b(chaar|char)\b", "4"), (r"\b(paanch|panch)\b", "5"),
    # "do" is both English and Hindi for two, so it counts only next to something you can count.
    (r"\bdo (?=(plate|biryani|dosa|thali|paneer|chicken|vada|idli|log|egg|veg|mutton|masala|pav|pani|butter|dal)\b)", "2 "), (r"\bdo (?=kar\b)", "2 "),
    (r"\b(aur)\b", "add"), (r"\b(kahan|kaha) (hai|pahuncha)\b", "where is"),
    (r"\b(cha+h?i?y?e|mangwa do|mangao|mangwao|khilao|bhej do|dedo|de do|la do)\b", "want"),
    (r"\b(kuchh?)\b", "something"), (r"\b(accha|achha|badhiya)\b", "nice"), (r"\b(mujhe|muje|mujhko|mere liye)\b", ""),
]
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10, "dozen": 12, "couple": 2}
_NUM = r"(\d{1,5}|" + "|".join(_NUMBERS) + r")"

_ALLERGEN_WORDS = {
    "peanut": r"peanuts?|groundnuts?", "dairy": r"dairy|milk|lactose", "gluten": r"gluten|wheat",
    "soy": r"soya?", "egg": r"eggs?", "shellfish": r"shellfish|prawns?|shrimps?|crabs?",
    "tree_nut": r"tree[ -]?nuts?|cashews?|almonds?|pistachios?", "nuts": r"nuts?",
}
_ANY_ALLERGEN = "|".join(f"(?:{p})" for p in _ALLERGEN_WORDS.values())
_LIST = rf"(?:(?:{_ANY_ALLERGEN})(?:\s*(?:,|and|or|&|/)\s*(?:no\s+)?)?)+"

_CUISINE_WORDS = [
    (r"\bsouth indian\b", "South Indian"), (r"\bnorth indian|punjabi\b", "North Indian"),
    (r"\b(chinese|indo-?chinese)\b", "Chinese"), (r"\b(desserts?|sweets?|sweet dish)\b", "Desserts"),
    (r"\bsea ?food\b", "Seafood"), (r"\b(street food|chaat)\b", "Street Food"),
    (r"\b(healthy|light|diet food)\b", "Healthy"),
]

# Words that carry no information about which food is wanted.
_NOISE = set("""a an the i we you me my our us it its is am are was be been to of for from at in on by with and or but
please pls plz hi hey hello order get want need like love would could can will shall should give bring send have has find show
list tell suggest recommend recommended recommendation pick choose something anything some any food meal meals eat eating
hungry nice good great tasty yummy delicious best better favourite nearby near here now today tonight quickly
im i'm id i'd ill i'll lets let's whatever they that this there one ones options option what whats what's which place
restaurant dish dishes item items order's office home party friends family people person persons us just also add more
less than under below max within up upto minutes minute mins min rs rupees rupee inr budget around about total
breakfast lunch dinner snack snacks brunch evening morning night late spicy mild hot free no not without allergic allergy
avoid vegetarian veg vegan pure jain nonveg non fast quick asap cheap cheapest new fresh hai ho hoon hu ka ki ke ko
se wala wali yaar bhai khana khaana karo kar do kardo ji plate plates portion portions so as if then really very bit
too much make made serve serves serving deliver delivers delivered delivery arrives arrive arriving reach reaches
nahi max exactly only again fine works yes yeah where surprise usual team arriving instead place
remove delete drop take out swap replace change switch exchange cart basket checkout preview menu cancel track double kar same all every eggetarian rated rating rate stars star above over kitchen dietary""".split())


@dataclass
class Request:
    text: str                                   # the message after Hinglish and number clean-up
    kind: str = "order"                         # see _kind() for the list
    query: str = ""                             # dish words
    known_food: bool = False                    # do we sell anything with those words?
    old: str = ""                               # in "swap X for Y": X
    cuisine: str | None = None
    restaurant: str = ""
    quantity: int | None = None
    max_total: int | None = None
    max_eta: int | None = None
    min_rating: float | None = None
    spice: str | None = None                    # "hot" | "mild" | "less" | "more"
    diet: str | None = None                     # what kind of dish is wanted now
    diet_rule: str | None = None                # "I am vegetarian": holds for the whole order
    avoid: list[str] = field(default_factory=list)
    meal: str | None = None
    fast: bool = False
    cheap: bool = False
    browse: bool = False                        # "show me options" rather than "order"
    pick: int | None = None                     # "the second one"
    adding: bool = False                        # "also add ..."

    @property
    def has_anchor(self) -> bool:
        """Is there anything here that says what to eat? 'something nice' has nothing; 'spicy under 300' does."""
        return bool(self.query or self.cuisine or self.restaurant or self.spice or self.max_total or self.max_eta
                    or self.diet or self.avoid or self.meal or self.fast or self.cheap or self.min_rating)


def _number(word: str) -> int:
    return _NUMBERS.get(word) or int(word)


def understand(message: str) -> Request:
    text = " ".join(message.lower().replace("’", "'").replace("non-veg", "non veg").replace("₹", " rs ").split())
    for pattern, english in _HINGLISH:
        text = re.sub(pattern, english, text)
    text = " ".join(text.split())
    r = Request(text=text)
    left = text                                 # what is still unexplained; each step removes what it used

    def take(pattern: str) -> re.Match | None:
        nonlocal left
        match = re.search(pattern, left)
        if match:
            left = left[:match.start()] + " | " + left[match.end():]
        return match

    # Allergens to avoid: "no peanuts or dairy", "allergic to soy", "gluten free", "peanut nahi", "nut allergy"
    for pattern in (rf"\b(?:no|without|avoid|allergic to|allergy to|exclude|skip|(?:can't|cannot|can not|don't|do not) (?:have|eat|take))\s+(?:any\s+|the\s+)?({_LIST})",
                    rf"\b({_ANY_ALLERGEN})[ -]?(?:free|allergy|allergies|allergic|nahi)\b"):
        while match := take(pattern):
            r.avoid += [name for name, words in _ALLERGEN_WORDS.items() if re.search(rf"\b(?:{words})\b", match[1])]
    if "nuts" in r.avoid:                       # plain "nuts" means both kinds
        r.avoid = [a for a in r.avoid if a != "nuts"] + ([] if "tree_nut" in r.avoid else ["peanut", "tree_nut"])
    if take(r"\begg ?less\b"):
        r.avoid.append("egg")

    # Diet
    if take(r"\bvegan\b"):
        r.diet_rule, r.avoid = "veg", r.avoid + ["dairy", "egg"]
    if re.search(r"\bjain\b|\bno onion", text):
        r.diet = r.diet_rule = "jain"
    elif re.search(r"\b(i am|i'm|im|we are|we're|main|hum|as an?|pure)\s+(a\s+|pure\s+)?(veg|vegetarian)\b", text):
        r.diet = r.diet_rule = "veg"
    elif re.search(r"\beggetarian\b", text):
        r.diet = r.diet_rule = "eggetarian"
    elif re.search(r"(?<!non )\b(veg|vegetarian)\b", text):
        r.diet = "veg"
    r.diet = r.diet or r.diet_rule
    r.avoid = sorted(set(r.avoid))

    # Time before money, so "in 30 minutes" is never read as Rs 30
    if match := take(rf"\b(?:in|within|under|max|by|less than)?\s*{_NUM}\s*(?:max\s*)?(?:minutes?|mins?|min)\b"):
        r.max_eta = _number(match[1])
    r.fast = bool(re.search(r"\b(fast|quick|quickly|asap|fastest|quickest)\b", text))
    if match := take(r"\b(?:rated|rating)?\s*(?:above|over|at least|min(?:imum)?)?\s*([1-5](?:\.\d)?)\s*(?:\+\s*)?"
                     r"(?:stars?|\+? ?rated|rating)\b"):
        r.min_rating = float(match[1])
    money = rf"(?:rs\.? ?|inr ?)?{_NUM}(?: ?rs\b| ?rupees?| ?bucks)?"
    if match := (take(rf"\b(?:under|below|within|less than|up ?to|max(?:imum)?|budget(?: of| is)?|not more than)\s+{money}")
                 or take(rf"\b{money}\s+(?:max|budget|or less)\b") or take(rf"\brs\.? ?{_NUM}\b")):
        r.max_total = _number(match[1])
    r.cheap = bool(re.search(r"\b(cheap|cheapest|cheaper)\b", text))

    # Spice and meal
    if re.search(r"\b(less|not so|not too|not very) (spicy|hot)\b|\b(milder|less spice)\b", text):
        r.spice = "less"
    elif re.search(r"\b(more spicy|spicier)\b", text):
        r.spice = "more"
    elif re.search(r"\b(mild|not spicy|non[ -]?spicy|no spice)\b", text):
        r.spice = "mild"
    elif re.search(r"\bspicy\b", text):
        r.spice = "hot"
    if match := re.search(r"\b(breakfast|lunch|dinner|snack|brunch)s?\b", text):
        r.meal = match[1]

    # Restaurant: "from Spice House 7". The last clause may hold the name, so stop at punctuation.
    if match := take(r"\b(?:from|at|menu of|menu for)\s+((?:[a-z]+(?:'s)?\s+){1,3}\d{1,3})\b") \
            or take(r"\b(r\d{3})\b") or take(r"\bfrom\s+([a-z' ]+?)(?=\s*(?:[,.|?!]|$| for | under | please))"):
        r.restaurant = match[1].strip().replace("'s", "")
        if not set(re.findall(r"[a-z]+", r.restaurant)) - _NOISE:   # "from there", "from the same place"
            r.restaurant = ""

    # Quantity and "the second one"
    if match := take(r"\b(?:the )?(first|second|third|fourth|1st|2nd|3rd|4th)( one| option)?\b"):
        r.pick = {"f": 1, "1": 1, "2": 2, "3": 3, "4": 4}.get(match[1][0]) or {"second": 2, "third": 3}[match[1]]
        r.pick = 4 if match[1] == "fourth" else r.pick
    elif match := take(r"\boption (\d)\b"):
        r.pick = int(match[1])
    if re.search(r"\bdouble (it|that)\b", text):
        r.quantity = 2
    elif match := (take(rf"\b(?:make (?:it|that|them)|change (?:it )?to|for)\s+{_NUM}\b") or take(rf"\b{_NUM}\b")):
        r.quantity = _number(match[1])

    r.browse = bool(re.search(r"\b(show|list|options?|what|which|browse|menu|suggest|recommendations?)\b"
                              r"|^(is|are|does|do you|how)\b", text)) \
        and not re.search(r"\b(order|book|add|get me|want)\b", text)
    r.adding = bool(re.search(r"\b(add|also|along with|as well|too)\b", text))

    r.kind = _kind(text)
    if r.kind == "swap":
        r.old, left = _split_swap(left)
    r.query, r.known_food = _food_words(left)
    if not r.known_food:                          # "chaat" alone is a cuisine; "sprouts chaat" is a dish
        for pattern, cuisine in _CUISINE_WORDS:
            if re.search(pattern, left):
                r.cuisine = cuisine
                r.query = " ".join(w for w in r.query.split() if not re.search(pattern, w) and w not in
                                   ("indian", "south", "north", "street", "sweet", "sea", "healthy", "punjabi"))
                break
    return r


def _food_words(text: str) -> tuple[str, bool]:
    """Return (words that may name a dish, whether we actually sell a dish with them)."""
    words = [w for w in re.findall(r"[a-z']+", text) if w not in _NOISE]
    veg_prefix = re.search(r"(?<!non )\bveg (biryani|thali|noodles?|manchurian|hakka|dum)\b", text)
    known = set()
    for name in catalog.dish_names():
        known |= set(catalog.words_of(name))
    matched = [w for w in words if set(catalog.words_of(w)) & known and w not in ("indian", "street", "sweet", "chaat")]
    if len(words) > 1 and matched:              # "chatty words + paneer" -> keep only the food
        words = [w for w in words if w in matched or w == "chaat"]
    if veg_prefix:
        words.insert(0, "veg")
    return " ".join(words), bool(matched)


def several_dishes(text: str) -> list[Request]:
    """'2 egg biryani and 1 paneer biryani' -> two requests. Empty if the message names only one dish."""
    parts = [understand(p) for p in re.split(r"\b(?:and|add|plus)\b|[&+]", text) if p.strip()]
    return parts if len(parts) > 1 and all(p.known_food and p.kind == "order" for p in parts) else []


def _split_swap(text: str) -> tuple[str, str]:
    """'swap the paneer for something less spicy' -> ('paneer', 'something less spicy')"""
    match = re.search(r"\b(?:swap|replace|change|switch|exchange)\b(.*?)\b(?:for|with|to|by)\b(.*)", text)
    if match:
        return _food_words(match[1])[0], match[2]
    if match := re.search(r"\binstead of\b(.*)", text):
        return _food_words(match[1])[0], text[:match.start()]
    if match := re.search(r"(.*)\bswap\b(.*)", text):            # Hinglish: "paneer swap <new>"
        return _food_words(match[1])[0], match[2]
    return "", text


def _kind(text: str) -> str:
    """What the user wants done. The order matters: specific phrases first, plain ordering last."""
    rules = [
        ("cancel", r"\bcancel\b"),
        ("track", r"\b(track|where is|where's|wheres|status|how long|kab tak)\b|\border kaha"),
        ("clear", r"\b(empty|clear|start over|reset)\b.*\b(cart|basket)\b|\bstart over\b|\bstart (a )?new cart\b"),
        ("usual", r"\b(usual|the same as last time|last order|reorder|order again|same again)\b"),
        ("swap", r"\b(swap|replace|switch|exchange|instead of)\b|\bchange (the|my|it)\b.*\b(to|for|with)\b(?! \d)"),
        ("quantity", rf"\b(make|change) (it|that|them|the [a-z ]+?)\s*(to )?{_NUM}\b|\bdouble (it|that)\b|\b\d+ kar\b"),
        ("remove", r"\b(remove|delete|take out|drop)\b"),
        ("cart", r"\b(show|view|see|what's in|whats in)\b.*\b(cart|basket)\b|^cart$"),
        ("checkout", r"\b(checkout|check out|preview|place (the|my) order|that's all|thats all|done)\b"),
        ("menu", r"\bmenu\b"),
        ("profile", r"\b(change|update|set|edit)\b.*\b(address|diet|allerg\w+|profile|city)\b"),
        ("greeting", r"^(hi|hello|hey|namaste|yo|good (morning|evening|afternoon))\b[ !.a-z]{0,12}$"),
        ("help", r"\b(help|what can you do|who are you)\b"),
        ("thanks", r"^(thanks|thank you|shukriya|dhanyavaad|ok|okay|cool)\b[ !.a-z]{0,10}$"),
    ]
    return next((kind for kind, pattern in rules if re.search(pattern, text)), "order")
