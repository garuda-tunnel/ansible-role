variable "collection" {
  description = "Collection git+https/ssh/file URL and immutable semver tag or 40-hex commit ref, or an absolute development directory containing galaxy.yml with no ref."
  type = object({
    source = string
    ref    = optional(string)
  })
  nullable = false

  validation {
    condition     = can(regex("^git\\+(https|ssh|file)://[^,\\s]+$", var.collection.source)) || (can(regex("^/", var.collection.source)) && try(fileexists("${var.collection.source}/galaxy.yml"), false))
    error_message = "collection.source must be a git+https/ssh/file URL without commas or whitespace, or an absolute directory containing galaxy.yml."
  }

  validation {
    condition     = startswith(var.collection.source, "git+") ? can(regex("^(v?[0-9]+\\.[0-9]+\\.[0-9]+(-[0-9A-Za-z.-]+)?|[0-9a-f]{40})$", var.collection.ref)) : var.collection.ref == null
    error_message = "collection.ref must be an immutable semver tag or 40-hex commit for git sources and must be omitted for local paths."
  }
}

variable "playbook" {
  description = "Collection playbook FQCN, namespace.collection.playbook, using lowercase letters, digits and underscores."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[a-z][a-z0-9_]*\\.[a-z][a-z0-9_]*\\.[a-z][a-z0-9_]*$", var.playbook))
    error_message = "playbook must be a lowercase namespace.collection.playbook FQCN."
  }
}

variable "hosts" {
  description = "SSH inventory: the execution hosts plus any delegation hosts; every entry is part of the run hash. Private key files are controller paths; their contents are never read by this module."
  type = map(object({
    address              = string
    port                 = optional(number, 22)
    user                 = string
    ssh_private_key_file = string
    vars                 = optional(map(string), {})
  }))
  nullable = false

  validation {
    condition     = length(var.hosts) > 0
    error_message = "hosts must contain at least one host."
  }

  validation {
    condition     = alltrue([for name in keys(var.hosts) : can(regex("^[A-Za-z0-9][A-Za-z0-9_.-]*$", name))])
    error_message = "hosts names must begin with a letter or digit and contain only letters, digits, underscores, dots or hyphens."
  }

  validation {
    condition     = !anytrue([for name in keys(var.hosts) : contains(["all", "ungrouped", "localhost", "127.0.0.1"], name)])
    error_message = "hosts names must not be all, ungrouped, localhost or 127.0.0.1: they are reserved by Ansible."
  }

  validation {
    condition     = alltrue([for host in values(var.hosts) : can(regex("^[^-\\s]\\S*$", host.address))])
    error_message = "hosts address must be non-empty, must not start with a hyphen and must contain no whitespace."
  }

  validation {
    condition     = alltrue([for host in values(var.hosts) : host.port >= 1 && host.port <= 65535 && floor(host.port) == host.port])
    error_message = "hosts port must be an integer in 1..65535."
  }

  validation {
    condition     = alltrue([for host in values(var.hosts) : can(regex("^\\S+$", host.user))])
    error_message = "hosts user must be non-blank and contain no whitespace."
  }

  validation {
    condition     = alltrue([for host in values(var.hosts) : can(regex("^/", host.ssh_private_key_file))])
    error_message = "hosts ssh_private_key_file must be an absolute controller path."
  }

  validation {
    condition     = alltrue(flatten([for host in values(var.hosts) : [for key in keys(host.vars) : !startswith(key, "ansible_")]]))
    error_message = "hosts vars must not contain keys starting with ansible_; connection settings belong in hosts fields."
  }
}

variable "limit" {
  description = "Inventory host names to run against. Null (the default) runs against every host; delegation can still use hosts outside the limit. Always set it when delegation-only hosts are present."
  type        = list(string)
  default     = null

  validation {
    condition     = var.limit == null ? true : length(var.limit) > 0 && alltrue([for name in var.limit : contains(keys(var.hosts), name)])
    error_message = "limit must be null or a non-empty list of names present in hosts."
  }
}

variable "vars" {
  description = "Public extra vars as an object/map, including nested JSON values. Supply only paths to secret files, never secret contents; ansible_* overrides are forbidden."
  type        = any
  default     = {}
  nullable    = false

  validation {
    condition     = can(keys(var.vars))
    error_message = "vars must be an object or map."
  }

  validation {
    condition     = try(alltrue([for key in keys(var.vars) : !startswith(key, "ansible_")]), false)
    error_message = "vars must not contain top-level keys starting with ansible_; connection settings belong in hosts."
  }
}

variable "host_key_check" {
  description = "Verify SSH host keys using the caller's known_hosts settings. Disable only for disposable hosts."
  type        = bool
  default     = true
  nullable    = false
}

variable "generation" {
  description = "Opaque re-run token. Change it after rebuilding a machine or changing secret-file contents without changing their paths."
  type        = string
  default     = ""
  nullable    = false
}

variable "timeout" {
  description = "Hard time budget for collection installation and the playbook, as a positive integer followed by s, m or h."
  type        = string
  default     = "30m"
  nullable    = false

  validation {
    condition     = can(regex("^[1-9][0-9]*[smh]$", var.timeout))
    error_message = "timeout must be a positive integer followed by s, m or h."
  }
}

variable "ansible_requirements" {
  description = "Absolute controller path to an existing requirements pin file. Null uses this module's requirements.txt; changing the file contents triggers a re-run."
  type        = string
  default     = null

  validation {
    condition     = var.ansible_requirements == null ? true : can(regex("^/", var.ansible_requirements)) && fileexists(var.ansible_requirements)
    error_message = "ansible_requirements must be null or an absolute path to an existing file."
  }
}
