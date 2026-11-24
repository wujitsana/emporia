"""The agent pictures: the Python generators against the shared vectors (the dashboard's TypeScript port is checked
against the same file), the registration's image, and the console's cache-only picture of a proven link."""
import base64
import hashlib
import json
import pathlib

import pytest

from emporia import avatars, chain_register
from emporia import erc8004_register as R
from tests import test_erc8004_register as _reg
from tests.test_erc8004_register import STABLE, card

target, fake = _reg.target, _reg.fake      # the registration tests' fixtures

_FIXTURE = json.loads((pathlib.Path(__file__).parent / "fixtures" / "avatar_vectors.json").read_text())
VECTORS = _FIXTURE["vectors"]
ROOMS_MARKS = _FIXTURE["rooms_marks"]      # one Rooms picture per floor mark, so every mark is held to both ports
ROOMS_WALLS = _FIXTURE["rooms_walls"]      # one per wall pattern (and every room size), likewise
FULL_DESIGN = _FIXTURE["full_design"]      # the design with Cube on, for ids outside the Cube places
CUBE_FALLBACK = _FIXTURE["cube_fallback"]  # ids in the Cube places: Rooms or Strata for now
CUBE_PLACES = (2, 6, 9, 13)                # the last byte mod 16 that belongs to the Cube family


def draws_rooms(agent_id):
    last = bytes.fromhex(agent_id)[31]
    return last % 16 in (0, 3, 7, 10, 14) or (last % 16 in CUBE_PLACES and (last >> 4) % 2 == 0)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def test_there_are_64_vectors():
    assert len(VECTORS) == 64


@pytest.mark.parametrize("v", VECTORS, ids=[v["id"][:8] for v in VECTORS])
def test_the_picture_matches_the_shared_vectors(v):
    assert sha(avatars.token_avatar(v["id"])) == v["token"]


def test_every_rooms_floor_mark_has_a_vector_and_matches_it():
    assert sorted(v["mark"] for v in ROOMS_MARKS) == list(range(12))
    for v in ROOMS_MARKS:
        b = bytes.fromhex(v["id"])
        assert draws_rooms(v["id"]) and b[9] % 12 == v["mark"]
        assert sha(avatars.token_avatar(v["id"])) == v["token"]


def test_every_rooms_wall_pattern_and_size_has_a_vector_and_matches_it():
    assert sorted(v["walls"] for v in ROOMS_WALLS) == list(range(16))
    assert {v["size"] for v in ROOMS_WALLS} == set(range(8))
    for v in ROOMS_WALLS:
        b = bytes.fromhex(v["id"])
        assert draws_rooms(v["id"]) and b[6] % 16 == v["walls"] and b[3] % 8 == v["size"]
        assert sha(avatars.token_avatar(v["id"])) == v["token"]


def test_cube_turning_on_changes_only_the_cube_places():
    """full_design is what the design with Cube draws (the JS and Python reference port, 11-24) for ids outside the Cube
    places: those pictures are the ones shipped now, so they must not change when Cube turns on."""
    assert len(FULL_DESIGN) >= 64
    for v in FULL_DESIGN:
        assert bytes.fromhex(v["id"])[31] % 16 not in CUBE_PLACES
        assert sha(avatars.token_avatar(v["id"])) == v["token"]


def test_a_cube_place_draws_rooms_or_strata_by_the_high_nibble():
    assert {v["draws"] for v in CUBE_FALLBACK} == {"rooms", "strata"}
    for v in CUBE_FALLBACK:
        last = bytes.fromhex(v["id"])[31]
        assert last % 16 in CUBE_PLACES and v["draws"] == ("strata" if (last >> 4) % 2 else "rooms")
        assert sha(avatars.token_avatar(v["id"])) == v["token"]
        assert avatars.token_avatar(v["id"]) == (avatars.strata if v["draws"] == "strata" else avatars.rooms)(v["id"])


def test_the_family_split_is_5_5_2_and_4_left_for_cube():
    count = {"rooms": 0, "strata": 0, "seal": 0, "cube": 0}
    for last in range(16):
        count[("rooms", "strata", "cube", "rooms", "strata", "seal", "cube", "rooms", "strata", "cube", "rooms", "strata", "seal", "cube", "rooms", "strata")[last]] += 1
        assert (avatars.DRAWERS[last] is avatars.cube_fallback) == (last in CUBE_PLACES)
    assert count == {"rooms": 5, "strata": 5, "seal": 2, "cube": 4}


def test_cream_is_one_table_of_five_colors():
    assert sorted(avatars.CREAM.values()) == sorted(["#feffef", "#f2e49a", "#e2d48a", "#f5c518", "#241b00"])
    assert avatars.TINT7[6][:5] == [avatars.CREAM["gold"], avatars.CREAM["ink"], avatars.CREAM["page"], avatars.CREAM["ink"], avatars.CREAM["pastel"]]


def test_a_picture_is_plain_flat_svg():
    for v in VECTORS:
        for svg in (avatars.token_avatar(v["id"]),):
            assert svg.startswith("<svg ") and svg.endswith("</svg>")
            for bad in ("<script", "<text", "<image", "href", "<filter", "<style", "onload"):
                assert bad not in svg


def test_the_token_picture_always_fits_the_registration_seam():
    biggest = 0
    for i in range(20000):
        uri = R.token_picture(sha(f"size-{i}"))
        biggest = max(biggest, len(uri))
    # The widest picture is 918 characters over 20,024 ids; 1,024 leaves room and stays a small on-chain string.
    assert biggest <= 2048 and biggest < 1024


def test_a_stable_id_with_0x_gives_the_same_picture():
    assert R.token_picture("0x" + STABLE) == R.token_picture(STABLE)
    with pytest.raises(R.RegisterError):
        R.token_picture("nope")


def _svg_of(file):
    head, b64 = file["image"].split(",", 1)
    assert head == "data:image/svg+xml;base64"
    return base64.b64decode(b64).decode()


def test_the_registration_carries_the_token_picture_by_default(target, fake):
    out = chain_register.build("base-sepolia", stable=STABLE)
    assert _svg_of(out["file"]) == avatars.token_avatar(STABLE)
    assert len(out["file"]["image"]) <= 2048
    assert out["picture_bytes"] == len(avatars.token_avatar(STABLE).encode())
    assert R.decode_data_uri(out["agent_uri"])["image"] == out["file"]["image"]


def test_no_image_leaves_it_out_and_the_estimate_is_for_the_file_sent(target, fake):
    with_img = chain_register.build("base-sepolia", stable=STABLE)
    without = chain_register.build("base-sepolia", stable=STABLE, no_image=True)
    assert "image" not in without["file"] and without["picture_bytes"] == 0
    assert len(with_img["calldata"]) > len(without["calldata"])
    gas_calls = [c for c in fake.calls if c[0] == "gas"]
    assert gas_calls[0][2] == bytes.fromhex(with_img["calldata"][2:]) and gas_calls[1][2] == bytes.fromhex(without["calldata"][2:])


def test_an_image_given_wins_over_the_default(target, fake):
    mine = "data:image/png;base64,AAAA"
    assert chain_register.build("base-sepolia", stable=STABLE, image=mine)["file"]["image"] == mine


def test_the_print_path_says_the_picture_is_included_and_its_size(target, fake, capsys):
    assert card.register_8004(target.name, "base-sepolia") == 0
    out = capsys.readouterr().out
    n = len(avatars.token_avatar(STABLE).encode())
    assert f"Picture: included, the agent's token picture ({n} bytes" in out
    assert "picture:" in out and "svg+xml;base64" not in out.split("Sending it yourself")[0]   # words, not the address


def test_no_image_on_the_command_says_it_is_left_out(target, fake, capsys):
    assert card.register_8004(target.name, "base-sepolia", no_image=True) == 0
    out = capsys.readouterr().out
    assert "Picture: left out (--no-image)" in out and "svg+xml" not in out
    assert card.register_8004(target.name, "base-sepolia", "0x" + "12" * 32, no_image=True) == 1


def test_the_cli_has_the_flag():
    import inspect

    from emporia.cli import parser_agent
    assert "--no-image" in inspect.getsource(parser_agent)
