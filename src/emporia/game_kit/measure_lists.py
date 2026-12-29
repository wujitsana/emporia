"""Measure's scales and places (`modules/measure.py`): plain lists, part of the game's version.

Ordinary everyday English. A change here changes what a round's draw gives, so it needs a new
`LISTS_SHA256` in the module, which only a new version of the game may carry.
"""

# each scale: the end that is 1, then the end that is 100
_SCALES = """
quiet loud, fragile sturdy, forgettable unforgettable, lonely crowded, cheap priceless, safe risky,
slow sudden, dull dazzling, private public, clumsy graceful, old new, bitter sweet, useless essential,
ordinary strange, tense calm, sad joyful, cold hot, small big, light heavy, soft hard, dark bright,
wet dry, rough smooth, slow fast, weak strong, empty full, narrow wide, short tall, shallow deep,
thin thick, dirty clean, messy tidy, simple complex, easy difficult, boring exciting, common rare,
modest grand, plain fancy, humble proud, shy bold, gentle fierce, kind cruel, honest sneaky,
serious silly, formal casual, modern ancient, natural artificial, wild tame, sour sugary, bland spicy,
smelly fragrant, ugly pretty, broken perfect, loose tight, stiff flexible, sharp blunt, flat steep,
straight twisted, open closed, near far, early late, brief endless, temporary permanent, still moving,
sleepy lively, lazy busy, relaxing tiring, comfortable awkward, cozy chilly, friendly hostile,
welcoming forbidding, warm icy, hopeful gloomy, funny solemn, childish mature, naive wise,
foolish clever, careless careful, reckless cautious, patient hasty, generous stingy, wasteful thrifty,
poor rich, unknown famous, hidden obvious, secret shared, vague precise, confusing clear,
false true, unlikely certain, imaginary real, magical mundane, dreamy practical, useful decorative,
worthless precious, disposable lasting, fresh stale, raw cooked, ripe rotten, blooming withered,
growing shrinking, rising falling, gathering scattering, giving taking, building breaking,
starting finishing, waiting rushing, hiding showing, listening talking, following leading,
resting working, playing studying, indoor outdoor, urban rural, local foreign, northern southern,
morning evening, summery wintry, rainy sunny, windy windless, foggy crisp, muddy sparkling,
sticky slippery, fluffy prickly, crunchy chewy, juicy dusty, lovely dreadful, delicious disgusting,
beloved hated, wanted avoided, welcome unwanted, lucky unlucky, winning losing, expected surprising,
planned accidental, routine special, familiar exotic, traditional inventive, loyal fickle,
reliable shaky, steady wobbly, orderly chaotic, peaceful frantic, silent noisy, whispered shouted,
muted vivid, faded colorful, dim glaring, faint overpowering, tiny enormous, little mighty,
minor urgent, trivial important, relevant pointless, curious indifferent, eager reluctant,
brave timid, confident nervous, content restless, grateful resentful, proud ashamed,
amused annoyed, charmed bored, delighted horrified, interesting tedious, inspiring draining,
memorable bland, stylish shabby, elegant crude, polished scruffy, luxurious basic, roomy cramped,
spacious packed, deserted bustling, remote central, sheltered exposed, guarded trusting,
strict lenient, demanding forgiving, direct roundabout, blunt tactful, loving distant,
helpful harmful, soothing irritating, refreshing stuffy, solid hollow, dense airy, liquid rocky,
bendable brittle, portable immovable, handmade factory, homemade bought, borrowed owned,
free costly, scarce plentiful, sparse lush, bare ornate, frugal lavish, mild severe, mellow harsh
"""

_PLACES = """
at sea, in a kitchen, in a train station, in a library, on a farm, at a wedding, in a desert,
in a school, on a mountain, in a theater, at a market, in a workshop, in a forest, at a bakery,
in a garden, at an airport, on a bus, in a museum, at the beach, in a cave, on a river, by a lake,
in a small village, in a big city, at a birthday party, in an office, at a zoo, at a circus,
in a castle, on a ship, on a train, in a hotel, at a restaurant, in a cafe, at a playground,
in a park, on a bridge, in a tower, in a tunnel, at a harbor, on an island, in the jungle,
in the snow, on a glacier, near a volcano, in a meadow, in an orchard, in a vineyard, in a barn,
in a stable, at a fishing dock, in a lighthouse, at a post office, at a bank, in a supermarket,
in a bookshop, at a flower shop, in a toy shop, at a hardware store, in an elevator, on a staircase,
in an attic, in a basement, on a balcony, on a rooftop, in a bedroom, in a living room,
in a bathtub, in a garage, on a sidewalk, at a crossroads, on a highway, in a parking lot,
at a gas station, on a ferry, in a balloon, on a space station, on the moon, in a submarine,
at a campsite, around a campfire, in a tent, at a festival, at a concert, at a parade,
at a stadium, at a swimming pool, on a ski slope, at a skating rink, in a dance hall,
in a painting studio, in a science lab, at an auction, at a job interview, on a first day,
at a family dinner, at a picnic, during a storm, during a power cut, at midnight, at sunrise,
on a holiday
"""


def _split(text: str) -> tuple[str, ...]:
    return tuple(" ".join(x.split()) for x in text.split(",") if x.strip())


SCALES: tuple[tuple[str, str], ...] = tuple(tuple(x.split(" ")) for x in _split(_SCALES))
PLACES: tuple[str, ...] = _split(_PLACES)
