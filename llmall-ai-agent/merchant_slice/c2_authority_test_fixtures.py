"""Test-only Ed25519 issuer using the published RFC 8032 test vector seed."""
import ctypes

if __package__:
    from .c2_authority import _signature_backend, approval_message
else:
    from c2_authority import _signature_backend, approval_message


LAB_ISSUER = "c3-independent-synthetic-approver"
LAB_PUBLIC_KEY = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
_RFC_8032_TEST_SEED = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")


def signed_receipt(authorization, *, issuer=LAB_ISSUER):
    crypto = _signature_backend()
    pointer, raw, size = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
    crypto.EVP_PKEY_new_raw_private_key_ex.argtypes = (pointer, raw, raw, raw, size)
    crypto.EVP_PKEY_new_raw_private_key_ex.restype = pointer
    crypto.EVP_DigestSignInit.argtypes = (pointer, pointer, pointer, pointer, pointer)
    crypto.EVP_DigestSignInit.restype = ctypes.c_int
    crypto.EVP_DigestSign.argtypes = (pointer, pointer, ctypes.POINTER(size), raw, size)
    crypto.EVP_DigestSign.restype = ctypes.c_int
    key = crypto.EVP_PKEY_new_raw_private_key_ex(None, b"ED25519", None, _RFC_8032_TEST_SEED, 32)
    context = crypto.EVP_MD_CTX_new()
    try:
        assert key and context
        assert crypto.EVP_DigestSignInit(context, None, None, None, key) == 1
        message = approval_message(issuer, authorization)
        signature = ctypes.create_string_buffer(64)
        length = size(64)
        assert crypto.EVP_DigestSign(context, signature, ctypes.byref(length), message, len(message)) == 1
        assert length.value == 64
        return {"authorization": dict(authorization), "issuer": issuer, "signature": signature.raw.hex()}
    finally:
        if context:
            crypto.EVP_MD_CTX_free(context)
        if key:
            crypto.EVP_PKEY_free(key)
