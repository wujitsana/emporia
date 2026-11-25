"""Test helpers for the x402 round trip."""


def sign_challenge_for_test(body, key):
    """The payer's steps, composed here and only here: the shipped signer (`agent_wallet.sign_entry`) adds
    the caps and approvals around these same four calls and needs a wallet; a test of the 402 round trip
    does not."""
    from emporia import x402_payer as xp
    challenge = xp.payment_required_from(body)
    requirement = xp.select_requirement(challenge)
    return xp.payment_signature_header(
        xp.build_payment_payload(requirement, key, resource=challenge.get("resource")))
