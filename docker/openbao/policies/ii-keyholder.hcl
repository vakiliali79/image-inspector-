# Key holder: create, read, wrap and unwrap the daily epoch keys `ii-e-*` only.
# It cannot export a key, allow a plaintext backup, change a key's settings, delete a
# key, list keys, or reach any other path (verified on OpenBao 2.7.3). Deletion belongs
# to the reaper only. Two things a policy cannot express are enforced elsewhere: the
# reaper deletes `ii-e-` keys with a malformed name or a destruction time more than 60
# days ahead; and a key holder could rotate one of its own keys, which gives it nothing
# (it already holds the plaintext epoch keys; destruction deletes the whole key).
path "transit/keys/ii-e-*" {
  capabilities = ["create", "update", "read"]
  allowed_parameters = {
    "type" = ["aes256-gcm96"]
  }
}

path "transit/encrypt/ii-e-*" {
  capabilities = ["update"]
  allowed_parameters = {
    "plaintext"       = []
    "associated_data" = []
  }
}

path "transit/decrypt/ii-e-*" {
  capabilities = ["update"]
  allowed_parameters = {
    "ciphertext"      = []
    "associated_data" = []
  }
}

path "auth/token/renew-self" {
  capabilities = ["update"]
}

path "auth/token/lookup-self" {
  capabilities = ["read"]
}
