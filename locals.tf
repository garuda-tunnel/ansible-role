locals {
  requirements_file = var.ansible_requirements == null ? "${path.module}/requirements.txt" : var.ansible_requirements
  is_git            = startswith(var.collection.source, "git+")

  collection_tree_hash = local.is_git ? null : sha256(join("", [
    for filename in sort(tolist(fileset(var.collection.source, "{galaxy.yml,meta/**,playbooks/**,roles/**,plugins/**}"))) :
    "${filename}:${filesha256("${var.collection.source}/${filename}")}"
  ]))

  inventory = {
    all = {
      hosts = {
        for name, host in var.hosts : name => merge(host.vars, {
          ansible_host                 = host.address
          ansible_port                 = host.port
          ansible_user                 = host.user
          ansible_ssh_private_key_file = host.ssh_private_key_file
          ansible_host_key_checking    = var.host_key_check
          ansible_ssh_common_args      = var.host_key_check ? "-o StrictHostKeyChecking=yes" : "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"
        })
      }
    }
  }

  run_hash = sha256(jsonencode([
    var.collection, var.playbook, local.inventory, var.limit, var.vars,
    var.timeout, var.generation, filesha256(local.requirements_file),
    local.collection_tree_hash
  ]))
}
