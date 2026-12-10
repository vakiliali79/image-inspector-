# Reaper: deletes epoch keys whose destruction time (fixed in the key's name at creation)
# has passed, and invalid `ii-e-` keys (image_inspector/kms/reaper.py).
#
# Only exact one-segment paths are granted. A rule on `transit/keys/ii-e-*` would also
# match `.../rotate` and would let a POST create keys (OpenBao ignores parameters an
# endpoint does not use, so `required_parameters` cannot prevent that) - verified on
# OpenBao 2.7.3. With these rules the reaper can list key names, set `deletion_allowed`
# and delete; it cannot create, rotate, read, encrypt, decrypt, export, back up, trim or
# change any other setting. Its code only ever touches names that start with `ii-e-`,
# and this OpenBao holds no other Transit keys.
path "transit/keys" {
  capabilities = ["list"]
}

path "transit/keys/+" {
  capabilities = ["delete"]
}

path "transit/keys/+/config" {
  capabilities = ["update"]
  allowed_parameters = {
    "deletion_allowed" = []
  }
  required_parameters = ["deletion_allowed"]
}

path "auth/token/renew-self" {
  capabilities = ["update"]
}

path "auth/token/lookup-self" {
  capabilities = ["read"]
}
