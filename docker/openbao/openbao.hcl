# OpenBao server for Image Inspector (self-hosted KMS; docs/OPENBAO_FA.md).
#
# - Clients use only a Unix socket in the shared `openbao-run` volume; no published port,
#   and the container has no network (`network_mode: none`). The socket's group is 10010:
#   only the key holder and the reaper join that group. The container starts with umask 007, because
#   OpenBao 2.7.3 ignores `socket_mode` (checked; the socket would otherwise be 0755).
# - Integrated storage (Raft), single node, in the `openbao-data` volume. Never back this
#   volume up for longer than 6 days: a copy would keep destroyed epoch keys.
# - Shamir seal (default): manual unseal after every start; shares are kept offline.
# - OpenBao 2.7 has no mlock: disable or encrypt swap on the host.
ui = false
api_addr = "http://127.0.0.1:8200"
cluster_addr = "http://127.0.0.1:8201"

storage "raft" {
  path    = "/openbao/data"
  node_id = "ii-openbao-1"
}

# Raft needs a cluster address, which only a TCP listener provides. It is bound to the
# container's own loopback, and the container runs with `network_mode: none`, so nothing
# outside the container can reach it; clients use the Unix socket below.
# Only here, unauthenticated root-token generation is allowed (it still needs 2 unseal
# shares): reachable only through `docker compose exec openbao`, i.e. by the host's
# administrator, for the recovery in docs/OPENBAO_FA.md. The Unix socket, which the key
# holder and the reaper reach, keeps OpenBao's default (disabled).
listener "tcp" {
  address                                  = "127.0.0.1:8200"
  cluster_address                          = "127.0.0.1:8201"
  tls_disable                              = true
  disable_unauthed_generate_root_endpoints = false
}

listener "unix" {
  address                                  = "/openbao/run/openbao.sock"
  socket_group                             = "10010"
  disable_unauthed_generate_root_endpoints = true
  disable_unauthed_rekey_endpoints         = true
}
