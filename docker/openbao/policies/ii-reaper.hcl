# Reaper: deletes epoch keys whose destruction time (fixed in the key's name at creation)
# has passed, and invalid `ii-e-` keys (image_inspector/kms/reaper.py).
#
# Delete only, and only for names that start with `ii-e-`. The key holder marks each of
# its keys deletable (`deletion_allowed = true`) when it creates it, so the reaper needs
# no configuration right at all. Verified on OpenBao 2.7.3:
# - a key with another name cannot be configured or deleted with this token, even when
#   it is marked deletable;
# - the reaper cannot create, rotate, read, encrypt, decrypt, export, back up, trim or
#   configure any key.
# Not possible, and why it is not done: a rule granting `update` on `ii-e-*` (to let the
# reaper set `deletion_allowed` itself) also matches the key's own path and `/rotate`, and
# OpenBao ignores parameters an endpoint does not use, so that token could create and
# rotate keys whatever `allowed_parameters`/`required_parameters` say. A rule on
# `transit/keys/+/config` loses to `ii-e-*` by precedence, and `+` cannot match part of
# a name (`ii-e-+` matches nothing).
path "transit/keys" {
  capabilities = ["list"]
}

path "transit/keys/ii-e-*" {
  capabilities = ["delete"]
}

path "auth/token/renew-self" {
  capabilities = ["update"]
}

path "auth/token/lookup-self" {
  capabilities = ["read"]
}
