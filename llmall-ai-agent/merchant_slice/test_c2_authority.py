"""C2 authorization and credential boundary tests. No files or environment contain a real key."""
from hashlib import sha256
import pytest

from .c2_authority import (
    AUTHORITY_TYPE, CONTEXT_FIELDS, CREDENTIAL_AUTHORITY_TYPE, FIXED_AUTH_FIELDS,
    C2AuthorityError, C2AuthorityVerifier, OfflineCredentialReader, SyntheticCredentialSource,
)
from .c2_authority_test_fixtures import LAB_ISSUER, LAB_PUBLIC_KEY, signed_receipt


NOW = 1795840000
PROFILE = "c3-synthetic-fixture"
WIRE = b'{"fixture":"C2 synthetic canonical request"}'


@pytest.fixture
def permit():
    digest = sha256(WIRE).hexdigest()
    context = dict(
        requestId="a"*64, taskId="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        portfolioRunId="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        provider="DeepSeek", model="deepseek-flash",
        endpoint="https://api.deepseek.com/chat/completions",
        inputHash="b"*64, promptHash="c"*64, datasetHash="d"*64,
        reportHash="e"*64, evidenceProjectionHash="f"*64, wireBodyHash=digest,
        promptVersion="marketing-strategy-prompt.v1",
        outputSchemaVersion="marketing-strategy-output.v1", credentialProfileId=PROFILE,
    )
    authority = {**context, **FIXED_AUTH_FIELDS,
        "authorizationId":"cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        "nonce":"dddddddd-dddd-4ddd-8ddd-dddddddddddd", "expiry":NOW+180}
    return C2AuthorityVerifier(LAB_ISSUER,LAB_PUBLIC_KEY), context, authority


def test_exact_signature_and_independent_context(permit):
    verifier,context,auth=permit
    assert set(context)==CONTEXT_FIELDS
    assert auth["type"]==AUTHORITY_TYPE
    assert auth["credentialAuthorityType"]==CREDENTIAL_AUTHORITY_TYPE
    result=verifier.verify(signed_receipt(auth),context,WIRE,now=NOW)
    assert result==auth and result is not auth


@pytest.mark.parametrize("key,value",[
    ("requestId","0"*64),("inputHash","0"*64),("promptHash","0"*64),("datasetHash","0"*64),
    ("reportHash","0"*64),("evidenceProjectionHash","0"*64),("wireBodyHash","0"*64),
    ("taskId","eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"),
    ("portfolioRunId","ffffffff-ffff-4fff-8fff-ffffffffffff"),
    ("credentialProfileId","other-profile"),("provider","OtherProvider"),
    ("model","deepseek-v4-pro"),("endpoint","https://elsewhere.invalid/chat/completions"),
    ("promptVersion","old"),("outputSchemaVersion","old"),
])
def test_signed_grant_cannot_be_rebound_to_altered_context(permit,key,value):
    verifier, context, auth = permit
    with pytest.raises(C2AuthorityError):
        verifier.verify(signed_receipt(auth),{**context,key:value},WIRE,now=NOW)


@pytest.mark.parametrize("key,value",[
    ("type","LIVE_AB_ONESHOT"),("maxRequestCount",2),("maxRequestCount",True),
    ("maxInputTokens",8193),("maxOutputTokens",4096),("maxCostCny","0.11"),
    ("maxCostCny",.10),("targetModelVersion","UNVERIFIED"),
    ("credentialAuthorityType","LIVE_AB_ONESHOT"),("credentialReadCount",2),
    ("expiry",NOW),("nonce","not-a-uuid"),("authorizationId","untrusted"),
])
def test_even_validly_signed_out_of_contract_grants_are_denied(permit,key,value):
    verifier, context, auth = permit
    with pytest.raises(C2AuthorityError):
        verifier.verify(signed_receipt({**auth,key:value}),context,WIRE,now=NOW)


def test_wrong_signature_issuer_wire_and_untrusted_json(permit):
    verifier, context, auth = permit
    receipt=signed_receipt(auth)
    for bad in [
        {**receipt,"signature":"0"*128},
        signed_receipt(auth,issuer="c3-other-reviewer"),
        {"authorization":auth,"issuer":LAB_ISSUER},
        {**receipt,"publicKey":LAB_PUBLIC_KEY.hex()},
    ]:
        with pytest.raises(C2AuthorityError):
            verifier.verify(bad,context,WIRE,now=NOW)
    with pytest.raises(C2AuthorityError):
        verifier.verify(receipt,context,WIRE+b" ",now=NOW)


def test_credential_read_once_no_environment(permit,monkeypatch):
    verifier,context,auth=permit
    monkeypatch.setenv("DEEPSEEK_API_KEY","c3-ignored-inherited-fixture")
    expected="c3-synthetic-a001f00d"
    source=SyntheticCredentialSource(PROFILE,expected)
    consumed=set()

    def claim(binding, now):
        record=(binding["authorizationId"],binding["credentialProfileId"])
        if record in consumed:
            return False
        consumed.add(record)
        return True

    reader=OfflineCredentialReader(verifier,source,claim)
    receipt=signed_receipt(auth)
    assert reader.read(receipt,context,WIRE,now=NOW)==expected
    assert expected not in repr(source)
    with pytest.raises(C2AuthorityError,match="C2_CREDENTIAL_READ_DENIED"):
        reader.read(receipt,context,WIRE,now=NOW)


def test_wrong_profile_provider_expiry_and_unapproved_source_never_claim(permit):
    verifier,context,auth=permit
    receipt=signed_receipt(auth)
    source=SyntheticCredentialSource("wrong-profile","c3-synthetic-b001f00d")
    def no_claim(*args):
        pytest.fail("unauthorized read touched the credential store")
    with pytest.raises(C2AuthorityError):
        OfflineCredentialReader(verifier,source,no_claim).read(receipt,context,WIRE,now=NOW)
    allowed=SyntheticCredentialSource(PROFILE,"c3-synthetic-b001f00d")
    reader=OfflineCredentialReader(verifier,allowed,no_claim)
    with pytest.raises(C2AuthorityError):
        reader.read(receipt,{**context,"provider":"OtherProvider"},WIRE,now=NOW)
    with pytest.raises(C2AuthorityError):
        reader.read(receipt,context,WIRE,now=auth["expiry"])
    with pytest.raises(C2AuthorityError):
        OfflineCredentialReader(verifier,object(),no_claim)
    with pytest.raises(C2AuthorityError):
        SyntheticCredentialSource(PROFILE,"ordinary-input-is-not-a-synthetic-credential")
