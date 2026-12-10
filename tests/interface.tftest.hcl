# Plan-only contract tests: malformed connection data and template injection
# must fail before the controller can execute a collection.
variables {
  collection = { source = abspath("tests/fixtures/collection") }
  playbook   = "fixture.probe.echo"
  hosts = {
    node = {
      address              = "192.0.2.10"
      user                 = "admin"
      ssh_private_key_file = "/secure/id_ed25519"
    }
  }
}

run "accepts_base" {
  command = plan
  assert {
    condition     = local.inventory.all.hosts.node.ansible_port == 22
    error_message = "The default SSH port must be 22."
  }
  assert {
    condition     = local.inventory.all.hosts.node.ansible_ssh_common_args == "-o StrictHostKeyChecking=yes"
    error_message = "Host keys must be verified by default."
  }
}

run "accepts_git_tag" {
  command = plan
  variables {
    collection = { source = "git+https://example.net/acme/col.git", ref = "v1.2.3" }
  }
}

run "accepts_git_commit" {
  command = plan
  variables {
    collection = { source = "git+https://example.net/acme/col.git", ref = "0123456789abcdef0123456789abcdef01234567" }
  }
}

run "accepts_git_subdirectory" {
  command = plan
  variables {
    collection = { source = "git+https://example.net/acme/mono.git#/collections/probe/", ref = "v1.0.0" }
  }
}

run "accepts_limit" {
  command = plan
  variables {
    limit = ["node"]
  }
}

run "accepts_nested_vars" {
  command = plan
  variables {
    vars = { nested = { a = [1, null, true] } }
  }
}

run "rejects_branch" {
  command = plan
  variables {
    collection = { source = "git+https://example.net/acme/col.git", ref = "main" }
  }
  expect_failures = [var.collection]
}

run "rejects_ref_on_path" {
  command = plan
  variables {
    collection = { source = abspath("tests/fixtures/collection"), ref = "v1.0.0" }
  }
  expect_failures = [var.collection]
}

run "rejects_git_without_ref" {
  command = plan
  variables {
    collection = { source = "git+https://example.net/acme/col.git" }
  }
  expect_failures = [var.collection]
}

run "rejects_git_http" {
  command = plan
  variables {
    collection = { source = "git+http://example.net/acme/col.git", ref = "v1.0.0" }
  }
  expect_failures = [var.collection]
}

run "rejects_source_comma" {
  command = plan
  variables {
    collection = { source = "git+https://example.net/acme/col.git,v9.9.9", ref = "v1.0.0" }
  }
  expect_failures = [var.collection]
}

run "rejects_source_whitespace" {
  command = plan
  variables {
    collection = { source = "git+https://example.net/acme/col.git --force", ref = "v1.0.0" }
  }
  expect_failures = [var.collection]
}

run "rejects_relative_source" {
  command = plan
  variables {
    collection = { source = "./col" }
  }
  expect_failures = [var.collection]
}

run "rejects_missing_galaxy" {
  command = plan
  variables {
    collection = { source = "/nonexistent" }
  }
  expect_failures = [var.collection]
}

run "rejects_short_playbook" {
  command = plan
  variables {
    playbook = "probe.host"
  }
  expect_failures = [var.playbook]
}

run "rejects_uppercase_playbook" {
  command = plan
  variables {
    playbook = "Fixture.probe.host"
  }
  expect_failures = [var.playbook]
}

run "rejects_long_playbook" {
  command = plan
  variables {
    playbook = "fixture.probe.host.x"
  }
  expect_failures = [var.playbook]
}

run "rejects_empty_hosts" {
  command = plan
  variables {
    hosts = {}
  }
  expect_failures = [var.hosts]
}

run "rejects_host_name" {
  command = plan
  variables {
    hosts = {
      "bad name" = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_reserved_host_name_all" {
  command = plan
  variables {
    hosts = {
      all = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_reserved_host_name_ungrouped" {
  command = plan
  variables {
    hosts = {
      ungrouped = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_reserved_host_name_localhost" {
  command = plan
  variables {
    hosts = {
      localhost = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_reserved_loopback_name" {
  command = plan
  variables {
    hosts = {
      "127.0.0.1" = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_address_option" {
  command = plan
  variables {
    hosts = {
      node = { address = "-oProxyCommand=id", user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_address_whitespace" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10 extra", user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_port_zero" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10", port = 0, user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_port_above_maximum" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10", port = 65536, user = "admin", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_user_whitespace" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10", user = "a b", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_relative_key" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "id_ed25519" }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_host_connection_override" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "/secure/key", vars = { ansible_user = "other" } }
    }
  }
  expect_failures = [var.hosts]
}

run "rejects_vars_connection_override" {
  command = plan
  variables {
    vars = { ansible_become = "true" }
  }
  expect_failures = [var.vars]
}

run "rejects_vars_string" {
  command = plan
  variables {
    vars = "x"
  }
  expect_failures = [var.vars]
}

run "rejects_vars_list" {
  command = plan
  variables {
    vars = ["x"]
  }
  expect_failures = [var.vars]
}

run "rejects_empty_limit" {
  command = plan
  variables {
    limit = []
  }
  expect_failures = [var.limit]
}

run "rejects_unknown_limit" {
  command = plan
  variables {
    limit = ["ghost"]
  }
  expect_failures = [var.limit]
}

run "rejects_zero_timeout" {
  command = plan
  variables {
    timeout = "0m"
  }
  expect_failures = [var.timeout]
}

run "rejects_unitless_timeout" {
  command = plan
  variables {
    timeout = "30"
  }
  expect_failures = [var.timeout]
}

run "rejects_days_timeout" {
  command = plan
  variables {
    timeout = "1d"
  }
  expect_failures = [var.timeout]
}

run "rejects_relative_requirements" {
  command = plan
  variables {
    ansible_requirements = "requirements.txt"
  }
  expect_failures = [var.ansible_requirements]
}

run "rejects_jinja_nested_vars" {
  command = plan
  variables {
    vars = { a = ["{{ lookup('pipe','id') }}"] }
  }
  expect_failures = [terraform_data.run]
}

run "rejects_jinja_host_vars" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "/secure/key", vars = { x = "{% raw %}" } }
    }
  }
  expect_failures = [terraform_data.run]
}

run "rejects_jinja_user" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10", user = "{#c#}", ssh_private_key_file = "/secure/key" }
    }
  }
  expect_failures = [terraform_data.run]
}

run "rejects_jinja_override_vars" {
  command = plan
  variables {
    vars = { a = "#jinja2:variable_start_string:'[%' , variable_end_string:'%]'" }
  }
  expect_failures = [terraform_data.run]
}

run "rejects_jinja_override_host_vars" {
  command = plan
  variables {
    hosts = {
      node = { address = "192.0.2.10", user = "admin", ssh_private_key_file = "/secure/key", vars = { x = "#jinja2:lstrip_blocks:True" } }
    }
  }
  expect_failures = [terraform_data.run]
}

run "accepts_jinja_override_text_with_leading_space" {
  command = plan
  variables {
    vars = { a = " #jinja2:literal" }
  }
}
