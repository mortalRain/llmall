"""Linux integration smoke contract; container harness exercises mounts."""
def test_linux_interface_is_available_without_windows_bindings():
    from merchant_slice.c2_linux_runtime import TrustAnchorProvider, CredentialProvider
    assert callable(TrustAnchorProvider.load)
    assert callable(CredentialProvider.read)
