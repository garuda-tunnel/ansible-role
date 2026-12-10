# A failed create is tainted, so the next apply retries the playbook.
resource "terraform_data" "run" {
  triggers_replace = [local.run_hash]

  lifecycle {
    # Ansible treats extra vars as trusted template source on the controller:
    # besides the delimiters, a string starting with "#jinja2:" is a template
    # (ansible-core _jinja_bits.JINJA2_OVERRIDE); in JSON that is `"#jinja2:`.
    # shortcut: also refuses a string that merely contains `"#jinja2:`, relax if a consumer needs one.
    precondition {
      condition = !can(regex("\\{[{%#]|\"#jinja2:", jsonencode([
        var.collection, var.playbook, var.hosts, var.limit, var.vars,
        var.host_key_check, var.generation, var.timeout, var.ansible_requirements
      ])))
      error_message = "No input may contain the Jinja delimiters {{, {% or {#, or a string starting with #jinja2: (a Jinja override header); they would be evaluated as templates on the controller."
    }
  }

  provisioner "local-exec" {
    working_dir = path.module
    command     = "timeout --kill-after=30s \"$AR_TIMEOUT\" sh ./scripts/run.sh \"$$\""

    environment = {
      AR_SOURCE         = var.collection.source
      AR_REF            = var.collection.ref == null ? "" : var.collection.ref
      AR_PLAYBOOK       = var.playbook
      AR_INVENTORY      = jsonencode(local.inventory)
      AR_VARS           = jsonencode(var.vars)
      AR_LIMIT          = join("\n", coalesce(var.limit, []))
      AR_REQUIREMENTS   = abspath(local.requirements_file)
      AR_TIMEOUT        = var.timeout
      AR_HOST_KEY_CHECK = tostring(var.host_key_check)
      ANSIBLE_CONFIG    = "${abspath(path.module)}/ansible.cfg"
    }
  }
}
