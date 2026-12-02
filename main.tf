# Locals to construct environment details, services, and connectors
locals {
  environment_details = {
    "non-prod" = { display_name = "Non-Production" }
    "prod"     = { display_name = "Production" }
    "dev"      = { display_name = "Development" }
    "pilot"    = { display_name = "Pilot" }
    "staging"  = { display_name = "Staging" }
  }

  environments = {
    for env in var.environments : env => {
      display_name = lookup(local.environment_details, env, { display_name = title(replace(env, "-", " ")) }).display_name
      project_id   = "${var.project_id_prefix}${var.customer_id}-${env}"
      seat_count   = lookup(var.seat_allocations, env, 0)
    }
  }

  connector_meta = {
    "google_mail" = {
      display_name = "Gmail"
      service      = "gmail.googleapis.com"
      collection   = "gmail-collection"
      default_actions = [
        "send_message",
        "reply_to_mail_message",
        "create_label",
        "add_label_to_message",
        "download_attachment"
      ]
    }
    "google_calendar" = {
      display_name = "Google Calendar"
      service      = "calendar-json.googleapis.com"
      collection   = "calendar-collection"
      default_actions = [
        "create_calendar_event",
        "update_calendar_event"
      ]
    }
    "google_drive" = {
      display_name = "Google Drive"
      service      = "drive.googleapis.com"
      collection   = "drive-collection"
      default_actions = [
        "create_folder",
        "copy_file_or_folder",
        "upload_file",
        "update_file",
        "download_file"
      ]
    }
    "google_chat" = {
      display_name = "Google Chat"
      service      = "chat.googleapis.com"
      collection   = "chat-collection"
      default_actions = [
        "create_space",
        "reply_to_thread",
        "add_member_to_space",
        "send_message"
      ]
    }
  }

  # Map of all services that need to be enabled per customer environment project
  base_services = [
    "serviceusage.googleapis.com",
    "discoveryengine.googleapis.com",
    "cloudidentity.googleapis.com",
    "admin.googleapis.com",
    "gmail.googleapis.com",
    "calendar-json.googleapis.com",
    "people.googleapis.com",
    "drive.googleapis.com",
    "chat.googleapis.com",
    "iamcredentials.googleapis.com",
    "iam.googleapis.com"
  ]

  # Optional GEAP Agent Governance Foundation APIs (Mode 2: "foundation")
  geap_governance_services = [
    # 0. Service Usage Self-Inspection
    "serviceusage.googleapis.com",
    # 1. Agent Registry, Runtime & Identity Core
    "agentregistry.googleapis.com",
    "agentidentity.googleapis.com",
    "aiplatform.googleapis.com",
    # 2. Agent Gateway, Access Policy & Content Safety
    "networkservices.googleapis.com",
    "networksecurity.googleapis.com",
    "iap.googleapis.com",
    "modelarmor.googleapis.com",
    # 3. Agent Topology & OpenTelemetry Observability
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "cloudtrace.googleapis.com",
    "telemetry.googleapis.com",
    "observability.googleapis.com",
    "apphub.googleapis.com",
    "cloudasset.googleapis.com",
    "apptopology.googleapis.com"
  ]

  effective_services = distinct(concat(
    local.base_services,
    var.geap_governance_mode == "foundation" ? local.geap_governance_services : []
  ))

  project_services = merge([
    for env_key, env_val in local.environments : {
      for svc in local.effective_services : "${env_key}-${svc}" => {
        project_id = google_project.projects[env_key].project_id
        service    = svc
      }
    }
  ]...)

  geap_service_agent_apis = [
    "agentregistry.googleapis.com",
    "aiplatform.googleapis.com",
    "iap.googleapis.com",
    "modelarmor.googleapis.com"
  ]

  geap_service_identities = var.geap_governance_mode == "foundation" ? {
    for pair in setproduct(keys(local.environments), local.geap_service_agent_apis) :
    "${pair[0]}-${pair[1]}" => {
      env_key    = pair[0]
      project_id = google_project.projects[pair[0]].project_id
      service    = pair[1]
    }
  } : {}

  geap_admin_roles = [
    "roles/agentregistry.admin",
    "roles/modelarmor.admin",
    "roles/apptopology.viewer",
    "roles/cloudtrace.user",
    "roles/observability.viewAccessor",
    "roles/iam.accessPolicyViewer"
  ]

  geap_admin_iam_bindings = var.geap_governance_mode == "foundation" ? {
    for pair in setproduct(keys(local.environments), local.geap_admin_roles) :
    "${pair[0]}-${pair[1]}" => {
      env_key    = pair[0]
      project_id = google_project.projects[pair[0]].project_id
      role       = pair[1]
    }
  } : {}

  # Workspace OAuth 2.0 Web Application credentials for Actions
  effective_workspace_client_id = try(coalesce(
    trimspace(nonsensitive(try(var.workspace_oauth.client_id, ""))),
    trimspace(nonsensitive(try(var.workspace_auth.client_id, "")))
  ), "")

  effective_workspace_client_secret = sensitive(try(coalesce(
    trimspace(try(var.workspace_oauth.client_secret, "")),
    trimspace(try(var.workspace_auth.client_secret, ""))
  ), ""))

  has_workspace_client_secret = try(nonsensitive(local.effective_workspace_client_secret != ""), local.effective_workspace_client_secret != "")

  # Workspace connectors per environment (when enabled)
  workspace_environment_connectors = var.enable_connectors ? {
    for pair in setproduct(keys(local.environments), tolist(var.workspace_connectors)) :
    "${pair[0]}-${pair[1]}" => {
      env_key             = pair[0]
      connector           = pair[1]
      data_source         = pair[1]
      data_source_version = null
      display_name        = lookup(local.connector_meta, pair[1], { display_name = title(replace(pair[1], "_", " ")), service = "", collection = "${replace(pair[1], "_", "-")}-collection", default_actions = [] }).display_name
      collection_id = try(coalesce(trimspace(var.workspace_actions_config[pair[1]].collection_id)), "") != "" ? trimspace(var.workspace_actions_config[pair[1]].collection_id) : (
        (var.enable_workspace_actions || try(coalesce(var.workspace_actions_config[pair[1]].enable_actions, false), false))
        ? "${replace(pair[1], "_", "-")}-actions-collection"
        : lookup(local.connector_meta, pair[1], { display_name = "", service = "", collection = "${replace(pair[1], "_", "-")}-collection", default_actions = [] }).collection
      )
      project_id = google_project.projects[pair[0]].project_id
      entities = [
        {
          entity_name = pair[1]
          params      = null
        }
      ]
      connector_modes              = (var.enable_workspace_actions || try(coalesce(var.workspace_actions_config[pair[1]].enable_actions, false), false)) ? ["FEDERATED", "ACTIONS"] : ["FEDERATED"]
      sync_mode                    = null
      refresh_interval             = "0s"
      incremental_refresh_interval = null
      static_ip_enabled            = null
      auto_run_disabled            = null
      incremental_sync_disabled    = null
      enable_actions               = (var.enable_workspace_actions || try(coalesce(var.workspace_actions_config[pair[1]].enable_actions, false), false))
      enabled_actions = (var.enable_workspace_actions || try(coalesce(var.workspace_actions_config[pair[1]].enable_actions, false), false)) ? (
        length(try(coalesce(var.workspace_actions_config[pair[1]].enabled_actions, []), [])) > 0
        ? var.workspace_actions_config[pair[1]].enabled_actions
        : lookup(local.connector_meta, pair[1], { display_name = "", service = "", collection = "", default_actions = [] }).default_actions
      ) : []
      instance_uri = ""
    }
  } : {}

  workspace_connector_params = var.enable_connectors ? {
    for pair in setproduct(keys(local.environments), tolist(var.workspace_connectors)) :
    "${pair[0]}-${pair[1]}" => sensitive({})
  } : {}

  workspace_connector_action_params = var.enable_connectors ? {
    for pair in setproduct(keys(local.environments), tolist(var.workspace_connectors)) :
    "${pair[0]}-${pair[1]}" => sensitive(
      (var.enable_workspace_actions || try(coalesce(var.workspace_actions_config[pair[1]].enable_actions, false), false)) ? merge(
        { "auth_type" = "OAUTH" },
        local.effective_workspace_client_id != "" ? { "client_id" = local.effective_workspace_client_id } : {},
        local.effective_workspace_client_secret != "" ? { "client_secret" = local.effective_workspace_client_secret } : {},
        try(coalesce(var.workspace_actions_config[pair[1]].action_params, {}), {})
      ) : {}
    )
  } : {}

  # Map user-friendly or legacy auth type to canonical Discovery Engine auth_type
  effective_jira_auth_type = {
    "OAUTH"            = "OAUTH"
    "OAUTH2"           = "OAUTH"
    "BASIC_AUTH"       = "BASIC_AUTH"
    "API_TOKEN"        = "BASIC_AUTH"
    "OAUTH_TWO_LEGGED" = "OAUTH_TWO_LEGGED"
  }[var.jira_auth_type]

  effective_jira_instance_id = try(coalesce(
    trimspace(nonsensitive(try(var.jira_auth.instance_id, ""))),
    trimspace(try(var.jira_config.instance_id, ""))
  ), "")

  # Default data source and version based on auth type:
  # Discovery Engine 'jira' (Cloud) only accepts OAuth params (instance_uri, instance_id, client_id, client_secret),
  # whereas API_TOKEN / BASIC_AUTH uses 'jira_server' with (api_token_type, username, api_token) and destination_configs.
  effective_jira_data_source = local.effective_jira_auth_type == "BASIC_AUTH" ? "jira_server" : coalesce(var.jira_config.data_source, "jira")
  default_jira_version       = local.effective_jira_auth_type == "BASIC_AUTH" ? 1 : 3
  effective_jira_version     = coalesce(var.jira_config.data_source_version, local.default_jira_version)

  jira_server_entity_map = {
    "project"    = "projects"
    "issue"      = "issues"
    "attachment" = "attachments"
    "comment"    = "comments"
    "worklog"    = "worklogs"
  }

  jira_entity_params = merge(
    length(coalesce(var.jira_config.project_keys_include, [])) > 0 ? {
      "inclusion_filters" = {
        "projectKey" = var.jira_config.project_keys_include
      }
    } : {},
    length(coalesce(var.jira_config.project_keys_exclude, [])) > 0 ? {
      "exclusion_filters" = {
        "projectKey" = var.jira_config.project_keys_exclude
      }
    } : {}
  )

  # Atlassian Jira connector per environment (when enabled)
  jira_environment_connectors = var.enable_jira_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-jira" => {
      env_key             = env_key
      connector           = "jira"
      data_source         = local.effective_jira_data_source
      data_source_version = local.effective_jira_version
      display_name        = "Atlassian Jira"
      collection_id       = try(coalesce(trimspace(var.jira_config.collection_id)), "") != "" ? trimspace(var.jira_config.collection_id) : (contains(coalesce(var.jira_config.connector_modes, ["FEDERATED"]), "FEDERATED") ? "jira-federated-collection" : "jira-collection")
      project_id          = google_project.projects[env_key].project_id
      entities = [
        for e in coalesce(var.jira_config.entities, ["project", "issue", "attachment", "comment", "worklog"]) : {
          entity_name = local.effective_jira_data_source == "jira_server" ? lookup(local.jira_server_entity_map, e, e) : e
          params      = (contains(["project", "projects"], e) && length(local.jira_entity_params) > 0) ? jsonencode(local.jira_entity_params) : null
        }
      ]
      connector_modes              = coalesce(var.jira_config.enable_actions, false) ? distinct(concat(coalesce(var.jira_config.connector_modes, ["FEDERATED"]), ["ACTIONS"])) : coalesce(var.jira_config.connector_modes, ["FEDERATED"])
      sync_mode                    = contains(coalesce(var.jira_config.connector_modes, ["FEDERATED"]), "FEDERATED") ? null : var.jira_config.sync_mode
      refresh_interval             = coalesce(var.jira_config.refresh_interval, "86400s")
      incremental_refresh_interval = (local.effective_jira_data_source == "jira_server" || contains(coalesce(var.jira_config.connector_modes, ["FEDERATED"]), "FEDERATED")) ? null : var.jira_config.incremental_refresh_interval
      static_ip_enabled            = var.jira_config.static_ip_enabled
      auto_run_disabled            = var.jira_config.auto_run_disabled
      incremental_sync_disabled    = (local.effective_jira_data_source == "jira_server" || contains(coalesce(var.jira_config.connector_modes, ["FEDERATED"]), "FEDERATED")) ? null : var.jira_config.incremental_sync_disabled
      instance_uri                 = try(coalesce(var.jira_config.instance_uri), "")
      enable_actions               = coalesce(var.jira_config.enable_actions, false)
      enabled_actions              = coalesce(var.jira_config.enabled_actions, [])
    }
  } : {}

  jira_connector_params = var.enable_jira_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-jira" => sensitive(
      local.effective_jira_data_source == "jira_server" ? merge(
        { "api_token_type" = "BASIC_AUTH" },
        trimspace(try(coalesce(var.jira_auth.user_account), "")) != "" ? { "username" = var.jira_auth.user_account } : {},
        trimspace(try(coalesce(var.jira_auth.api_token), "")) != "" ? { "api_token" = var.jira_auth.api_token } : {},
        coalesce(var.jira_config.extra_params, {})
        ) : merge(
        try(coalesce(var.jira_config.instance_uri), "") != "" ? { "instance_uri" = var.jira_config.instance_uri } : {},
        local.effective_jira_instance_id != "" ? { "instance_id" = local.effective_jira_instance_id } : {},
        trimspace(try(coalesce(var.jira_auth.client_id), "")) != "" ? { "client_id" = var.jira_auth.client_id } : {},
        trimspace(try(coalesce(var.jira_auth.client_secret), "")) != "" ? { "client_secret" = var.jira_auth.client_secret } : {},
        coalesce(var.jira_config.extra_params, {})
      )
    )
  } : {}

  jira_connector_action_params = var.enable_jira_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-jira" => sensitive(
      merge(
        try(coalesce(var.jira_config.instance_uri), "") != "" ? { "instance_uri" = var.jira_config.instance_uri } : {},
        local.effective_jira_instance_id != "" ? { "instance_id" = local.effective_jira_instance_id } : {},
        { "auth_type" = "OAUTH" },
        trimspace(try(coalesce(var.jira_auth.client_id), "")) != "" ? { "client_id" = var.jira_auth.client_id } : {},
        trimspace(try(coalesce(var.jira_auth.client_secret), "")) != "" ? { "client_secret" = var.jira_auth.client_secret } : {}
      )
    )
  } : {}

  # Map user-friendly or legacy auth type to canonical Discovery Engine auth_type for Confluence
  effective_confluence_auth_type = {
    "OAUTH"            = "OAUTH"
    "OAUTH2"           = "OAUTH"
    "BASIC_AUTH"       = "BASIC_AUTH"
    "API_TOKEN"        = "BASIC_AUTH"
    "OAUTH_TWO_LEGGED" = "OAUTH_TWO_LEGGED"
  }[var.confluence_auth_type]

  # Confluence instance URI and instance ID with automatic fallback to Jira values when omitted
  effective_confluence_instance_uri = try(coalesce(
    trimspace(try(var.confluence_config.instance_uri, "")),
    trimspace(try(var.jira_config.instance_uri, ""))
  ), "")

  effective_confluence_instance_id = try(coalesce(
    trimspace(nonsensitive(try(var.confluence_auth.instance_id, ""))),
    trimspace(try(var.confluence_config.instance_id, "")),
    local.effective_jira_instance_id
  ), "")

  effective_confluence_client_id = sensitive(try(coalesce(
    trimspace(try(var.confluence_auth.client_id, "")),
    trimspace(try(var.jira_auth.client_id, ""))
  ), ""))

  effective_confluence_client_secret = sensitive(try(coalesce(
    trimspace(try(var.confluence_auth.client_secret, "")),
    trimspace(try(var.jira_auth.client_secret, ""))
  ), ""))

  effective_confluence_user_account = sensitive(try(coalesce(
    trimspace(try(var.confluence_auth.user_account, "")),
    trimspace(try(var.jira_auth.user_account, ""))
  ), ""))

  effective_confluence_api_token = sensitive(try(coalesce(
    trimspace(try(var.confluence_auth.api_token, "")),
    trimspace(try(var.jira_auth.api_token, ""))
  ), ""))

  # Default data source and version based on auth type:
  # Discovery Engine 'confluence' (Cloud) v4 supports FEDERATED and ACTIONS via OAuth (instance_uri, instance_id, client_id, client_secret),
  # whereas BASIC_AUTH / API_TOKEN uses 'confluence_server' v1 with (user_account, password) and destination_configs.
  effective_confluence_data_source = local.effective_confluence_auth_type == "BASIC_AUTH" ? "confluence_server" : coalesce(var.confluence_config.data_source, "confluence")
  default_confluence_version       = local.effective_confluence_auth_type == "BASIC_AUTH" ? 1 : 4
  effective_confluence_version     = coalesce(var.confluence_config.data_source_version, local.default_confluence_version)

  confluence_cloud_entity_map = {
    "blogpost"    = "blog"
    "spaces"      = "space"
    "pages"       = "page"
    "attachments" = "attachment"
    "comments"    = "comment"
    "whiteboards" = "whiteboard"
  }

  confluence_server_entity_map = {
    "space"      = "spaces"
    "page"       = "pages"
    "blog"       = "blogposts"
    "blogpost"   = "blogposts"
    "attachment" = "attachments"
    "comment"    = "comments"
  }

  confluence_cloud_space_params = merge(
    length(coalesce(var.confluence_config.space_keys_include, [])) > 0 ? {
      "inclusion_filters" = {
        "spaceKey" = var.confluence_config.space_keys_include
      }
    } : {},
    length(coalesce(var.confluence_config.space_keys_exclude, [])) > 0 ? {
      "exclusion_filters" = {
        "spaceKey" = var.confluence_config.space_keys_exclude
      }
    } : {}
  )

  confluence_server_space_params = merge(
    length(coalesce(var.confluence_config.space_keys_include, [])) > 0 ? {
      "inclusion_filters" = {
        "Key" = var.confluence_config.space_keys_include
      }
    } : {},
    length(coalesce(var.confluence_config.space_keys_exclude, [])) > 0 ? {
      "exclusion_filters" = {
        "Key" = var.confluence_config.space_keys_exclude
      }
    } : {}
  )

  confluence_space_entity_params = local.effective_confluence_data_source == "confluence_server" ? local.confluence_server_space_params : local.confluence_cloud_space_params

  # Atlassian Confluence connector per environment (when enabled)
  confluence_environment_connectors = var.enable_confluence_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-confluence" => {
      env_key             = env_key
      connector           = "confluence"
      data_source         = local.effective_confluence_data_source
      data_source_version = local.effective_confluence_version
      display_name        = "Atlassian Confluence"
      collection_id       = try(coalesce(trimspace(var.confluence_config.collection_id)), "") != "" ? trimspace(var.confluence_config.collection_id) : (contains(coalesce(var.confluence_config.connector_modes, ["FEDERATED"]), "FEDERATED") ? "confluence-federated-collection" : "confluence-collection")
      project_id          = google_project.projects[env_key].project_id
      entities = [
        for e in coalesce(var.confluence_config.entities, ["space", "page", "blog", "attachment", "comment"]) : {
          entity_name = local.effective_confluence_data_source == "confluence_server" ? lookup(local.confluence_server_entity_map, e, e) : lookup(local.confluence_cloud_entity_map, e, e)
          params      = (contains(["space", "spaces"], e) && length(local.confluence_space_entity_params) > 0) ? jsonencode(local.confluence_space_entity_params) : null
        }
      ]
      connector_modes              = coalesce(var.confluence_config.enable_actions, false) ? distinct(concat(coalesce(var.confluence_config.connector_modes, ["FEDERATED"]), ["ACTIONS"])) : coalesce(var.confluence_config.connector_modes, ["FEDERATED"])
      sync_mode                    = contains(coalesce(var.confluence_config.connector_modes, ["FEDERATED"]), "FEDERATED") ? null : var.confluence_config.sync_mode
      refresh_interval             = coalesce(var.confluence_config.refresh_interval, "86400s")
      incremental_refresh_interval = (local.effective_confluence_data_source == "confluence_server" || contains(coalesce(var.confluence_config.connector_modes, ["FEDERATED"]), "FEDERATED")) ? null : var.confluence_config.incremental_refresh_interval
      static_ip_enabled            = var.confluence_config.static_ip_enabled
      auto_run_disabled            = var.confluence_config.auto_run_disabled
      incremental_sync_disabled    = (local.effective_confluence_data_source == "confluence_server" || contains(coalesce(var.confluence_config.connector_modes, ["FEDERATED"]), "FEDERATED")) ? null : var.confluence_config.incremental_sync_disabled
      instance_uri                 = local.effective_confluence_instance_uri
      enable_actions               = coalesce(var.confluence_config.enable_actions, false)
      enabled_actions              = coalesce(var.confluence_config.enabled_actions, [])
    }
  } : {}

  confluence_connector_params = var.enable_confluence_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-confluence" => sensitive(
      local.effective_confluence_data_source == "confluence_server" ? merge(
        { "api_token_type" = "BASIC_AUTH" },
        local.effective_confluence_user_account != "" ? { "username" = local.effective_confluence_user_account } : {},
        local.effective_confluence_api_token != "" ? { "password" = local.effective_confluence_api_token } : {},
        coalesce(var.confluence_config.extra_params, {})
        ) : merge(
        local.effective_confluence_instance_uri != "" ? { "instance_uri" = local.effective_confluence_instance_uri } : {},
        local.effective_confluence_instance_id != "" ? { "instance_id" = local.effective_confluence_instance_id } : {},
        local.effective_confluence_client_id != "" ? { "client_id" = local.effective_confluence_client_id } : {},
        local.effective_confluence_client_secret != "" ? { "client_secret" = local.effective_confluence_client_secret } : {},
        coalesce(var.confluence_config.extra_params, {})
      )
    )
  } : {}

  confluence_connector_action_params = var.enable_confluence_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-confluence" => sensitive(
      merge(
        local.effective_confluence_instance_uri != "" ? { "instance_uri" = local.effective_confluence_instance_uri } : {},
        local.effective_confluence_instance_id != "" ? { "instance_id" = local.effective_confluence_instance_id } : {},
        { "auth_type" = "OAUTH" },
        local.effective_confluence_client_id != "" ? { "client_id" = local.effective_confluence_client_id } : {},
        local.effective_confluence_client_secret != "" ? { "client_secret" = local.effective_confluence_client_secret } : {}
      )
    )
  } : {}

  # Map user-friendly Slack auth type to canonical Discovery Engine auth_type
  effective_slack_auth_type = {
    "OAUTH"      = "OAUTH"
    "OAUTH2"     = "OAUTH"
    "BOT_TOKEN"  = "API_TOKEN"
    "USER_TOKEN" = "API_TOKEN"
    "API_TOKEN"  = "API_TOKEN"
  }[var.slack_auth_type]

  effective_slack_team_id = try(coalesce(
    trimspace(nonsensitive(try(var.slack_auth.team_id, ""))),
    trimspace(try(var.slack_config.team_id, ""))
  ), "")

  effective_slack_token = sensitive(try(coalesce(
    trimspace(try(var.slack_auth.bot_token, "")),
    trimspace(try(var.slack_auth.user_token, "")),
    trimspace(try(var.slack_auth.api_token, ""))
  ), ""))

  # Default data source version: Discovery Engine production pins "slack" to v3 (PUBLIC_GA Federated + Actions)
  default_slack_version     = 3
  effective_slack_version   = coalesce(var.slack_config.data_source_version, local.default_slack_version)
  effective_slack_modes     = coalesce(var.slack_config.enable_actions, false) ? distinct(concat(coalesce(var.slack_config.connector_modes, ["FEDERATED"]), ["ACTIONS"])) : coalesce(var.slack_config.connector_modes, ["FEDERATED"])
  is_slack_federated        = contains(local.effective_slack_modes, "FEDERATED") || local.effective_slack_version >= 3
  effective_slack_sync_mode = local.is_slack_federated ? null : (upper(coalesce(var.slack_config.sync_mode, "PERIODIC")) == "INCREMENTAL" ? "PERIODIC" : coalesce(var.slack_config.sync_mode, "PERIODIC"))

  slack_entity_params = merge(
    length(coalesce(var.slack_config.channels_include, [])) > 0 ? {
      "inclusion_filters" = {
        "channelId" = var.slack_config.channels_include
      }
    } : {},
    length(coalesce(var.slack_config.channels_exclude, [])) > 0 ? {
      "exclusion_filters" = {
        "channelId" = var.slack_config.channels_exclude
      }
    } : {},
    coalesce(var.slack_config.include_private_channels, false) ? {
      "include_private_channels" = true
    } : {},
    coalesce(var.slack_config.include_dms, false) ? {
      "include_dms" = true
    } : {}
  )

  # Slack Enterprise connector per environment (when enabled)
  slack_environment_connectors = var.enable_slack_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-slack" => {
      env_key             = env_key
      connector           = "slack"
      data_source         = coalesce(var.slack_config.data_source, "slack")
      data_source_version = local.is_slack_federated ? null : local.effective_slack_version
      display_name        = "Slack Enterprise"
      collection_id       = try(coalesce(trimspace(var.slack_config.collection_id)), "") != "" ? trimspace(var.slack_config.collection_id) : "slack-collection"
      project_id          = google_project.projects[env_key].project_id
      entities = [
        for e in coalesce(var.slack_config.entities, ["conversation", "message", "file"]) : {
          entity_name = e
          params      = (contains(["channel", "conversation"], e) && length(local.slack_entity_params) > 0) ? jsonencode(local.slack_entity_params) : null
        }
      ]
      connector_modes              = local.effective_slack_modes
      sync_mode                    = local.effective_slack_sync_mode
      refresh_interval             = local.is_slack_federated ? "86400s" : coalesce(var.slack_config.refresh_interval, "43200s")
      incremental_refresh_interval = local.is_slack_federated ? null : var.slack_config.incremental_refresh_interval
      static_ip_enabled            = var.slack_config.static_ip_enabled
      auto_run_disabled            = local.is_slack_federated ? null : var.slack_config.auto_run_disabled
      incremental_sync_disabled    = local.is_slack_federated ? null : var.slack_config.incremental_sync_disabled
      instance_uri                 = try(coalesce(var.slack_config.instance_uri), "")
      enable_actions               = coalesce(var.slack_config.enable_actions, false)
      enabled_actions              = coalesce(var.slack_config.enabled_actions, [])
    }
  } : {}

  slack_connector_params = var.enable_slack_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-slack" => sensitive(
      local.is_slack_federated ? merge(
        { "unused_auth_param" = "unused" },
        coalesce(var.slack_config.extra_params, {})
        ) : merge(
        { "auth_type" = local.effective_slack_auth_type },
        local.effective_slack_team_id != "" ? { "instance_id" = local.effective_slack_team_id } : {},
        local.effective_slack_token != "" ? { "auth_token" = local.effective_slack_token } : {},
        coalesce(var.slack_config.extra_params, {})
      )
    )
  } : {}

  slack_connector_action_params = var.enable_slack_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-slack" => sensitive(
      trimspace(try(coalesce(var.slack_auth.client_id), "")) != "" ? {
        "auth_type"     = "OAUTH"
        "auth_key"      = "ByoOAuth"
        "client_id"     = var.slack_auth.client_id
        "client_secret" = try(coalesce(var.slack_auth.client_secret), "")
        } : {
        "auth_type" = "OAUTH"
        "auth_key"  = "OAuth"
      }
    )
  } : {}

  # Entity parameters for Google People & Org Directory
  people_directory_entity_params = merge(
    coalesce(var.people_directory_config.include_suspended_users, false) ? { "include_suspended_users" = "true" } : {},
    length(coalesce(var.people_directory_config.org_units_include, [])) > 0 ? {
      "org_units" = var.people_directory_config.org_units_include
    } : {},
    length(coalesce(var.people_directory_config.custom_schemas_include, [])) > 0 ? {
      "custom_schemas" = var.people_directory_config.custom_schemas_include
    } : {}
  )

  # Map user-friendly or legacy data_source names to canonical Discovery Engine data_source
  effective_people_directory_data_source = "native_cloud_identity"

  # Google Cloud Identity / Workspace People & Org Directory connector per environment (when enabled)
  people_directory_environment_connectors = var.enable_people_directory_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-people-directory" => {
      env_key             = env_key
      connector           = "people_directory"
      data_source         = local.effective_people_directory_data_source
      data_source_version = null
      display_name        = coalesce(var.people_directory_config.display_name, "Google People Directory")
      collection_id       = coalesce(var.people_directory_config.collection_id, "people-directory-collection")
      project_id          = google_project.projects[env_key].project_id
      entities = [
        {
          entity_name = "users"
          params      = length(local.people_directory_entity_params) > 0 ? jsonencode(local.people_directory_entity_params) : null
        }
      ]
      connector_modes              = ["DATA_INGESTION"]
      sync_mode                    = "PERIODIC"
      refresh_interval             = coalesce(var.people_directory_config.refresh_interval, "86400s")
      incremental_refresh_interval = null
      static_ip_enabled            = false
      auto_run_disabled            = coalesce(var.people_directory_config.auto_run_disabled, false)
      incremental_sync_disabled    = false
      instance_uri                 = ""
      enable_actions               = false
      enabled_actions              = []
    }
  } : {}

  people_directory_connector_params = var.enable_people_directory_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-people-directory" => sensitive({
      "impersonated_user_email_address" = var.workspace_admin_email
      "super_admin_service_account"     = "service-${google_project.projects[env_key].number}@gcp-sa-discoveryengine.iam.gserviceaccount.com"
    })
  } : {}

  people_directory_connector_action_params = var.enable_people_directory_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-people-directory" => sensitive({})
  } : {}

  # Normalize singular/plural HubSpot CRM entity names to Discovery Engine schema
  hubspot_entity_map = {
    "contact" = "contacts"
    "company" = "companies"
    "deal"    = "deals"
    "ticket"  = "tickets"
    "owner"   = "owners"
    "note"    = "notes"
    "task"    = "tasks"
    "call"    = "calls"
    "email"   = "emails"
    "meeting" = "meetings"
  }

  effective_hubspot_token = sensitive(try(coalesce(
    trimspace(try(var.hubspot_auth.oauth_access_token, "")),
    trimspace(try(var.hubspot_auth.service_key, "")),
    trimspace(try(var.hubspot_auth.private_app_access_token, "")),
    trimspace(try(var.hubspot_auth.api_token, "")),
    trimspace(try(var.hubspot_auth.bearer_token, ""))
  ), ""))

  default_hubspot_actions = [
    "manage_crm_objects"
  ]

  effective_hubspot_modes = coalesce(var.hubspot_config.enable_actions, false) ? distinct(concat(coalesce(var.hubspot_config.connector_modes, ["FEDERATED"]), ["ACTIONS"])) : coalesce(var.hubspot_config.connector_modes, ["FEDERATED"])
  is_hubspot_federated    = contains(local.effective_hubspot_modes, "FEDERATED")

  # HubSpot CRM connector per environment (when enabled)
  hubspot_environment_connectors = var.enable_hubspot_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-hubspot" => {
      env_key             = env_key
      connector           = "hubspot"
      data_source         = coalesce(var.hubspot_config.data_source, "hubspot")
      data_source_version = var.hubspot_config.data_source_version
      display_name        = "HubSpot CRM"
      collection_id       = try(coalesce(trimspace(var.hubspot_config.collection_id)), "") != "" ? trimspace(var.hubspot_config.collection_id) : "hubspot-federated-collection"
      project_id          = google_project.projects[env_key].project_id
      entities = [
        for e in coalesce(var.hubspot_config.entities, ["contacts", "companies", "deals", "tickets"]) : {
          entity_name = lookup(local.hubspot_entity_map, e, e)
          params      = null
        }
      ]
      connector_modes              = local.effective_hubspot_modes
      sync_mode                    = local.is_hubspot_federated ? null : var.hubspot_config.sync_mode
      refresh_interval             = coalesce(var.hubspot_config.refresh_interval, "86400s")
      incremental_refresh_interval = local.is_hubspot_federated ? null : var.hubspot_config.incremental_refresh_interval
      static_ip_enabled            = var.hubspot_config.static_ip_enabled
      auto_run_disabled            = var.hubspot_config.auto_run_disabled
      incremental_sync_disabled    = local.is_hubspot_federated ? null : var.hubspot_config.incremental_sync_disabled
      instance_uri                 = try(coalesce(var.hubspot_config.instance_uri), "https://api.hubapi.com")
      enable_actions               = coalesce(var.hubspot_config.enable_actions, false)
      enabled_actions              = local.default_hubspot_actions
    }
  } : {}

  hubspot_connector_params = var.enable_hubspot_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-hubspot" => sensitive(
      merge(
        local.effective_hubspot_token != "" ? { "oauth_access_token" = local.effective_hubspot_token } : { "unused_auth_param" = "unused" },
        trimspace(try(coalesce(var.hubspot_auth.client_id), "")) != "" ? { "client_id" = var.hubspot_auth.client_id } : {},
        trimspace(try(coalesce(var.hubspot_auth.client_secret), "")) != "" ? { "client_secret" = var.hubspot_auth.client_secret } : {},
        trimspace(try(coalesce(var.hubspot_auth.refresh_token), "")) != "" ? { "refresh_token" = var.hubspot_auth.refresh_token } : {},
        coalesce(var.hubspot_config.extra_params, {})
      )
    )
  } : {}

  hubspot_connector_action_params = var.enable_hubspot_connector ? {
    for env_key, env_val in local.environments :
    "${env_key}-hubspot" => sensitive(
      trimspace(try(coalesce(var.hubspot_auth.client_id), "")) != "" ? {
        "auth_type"     = "OAUTH"
        "auth_key"      = "ByoOAuth"
        "client_id"     = var.hubspot_auth.client_id
        "client_secret" = try(coalesce(var.hubspot_auth.client_secret), "")
      } : {}
    )
  } : {}

  environment_connectors = merge(
    local.workspace_environment_connectors,
    local.jira_environment_connectors,
    local.confluence_environment_connectors,
    local.slack_environment_connectors,
    local.people_directory_environment_connectors,
    local.hubspot_environment_connectors
  )

  connector_params = merge(
    local.workspace_connector_params,
    local.jira_connector_params,
    local.confluence_connector_params,
    local.slack_connector_params,
    local.people_directory_connector_params,
    local.hubspot_connector_params
  )

  connector_action_params = merge(
    local.workspace_connector_action_params,
    local.jira_connector_action_params,
    local.confluence_connector_action_params,
    local.slack_connector_action_params,
    local.people_directory_connector_action_params,
    local.hubspot_connector_action_params
  )

  # Domain-Wide Delegation OAuth scopes derived dynamically from enabled/planned connectors
  dwd_workspace_enabled        = var.enable_connectors || contains(var.planned_connectors, "workspace")
  dwd_people_directory_enabled = var.enable_people_directory_connector || contains(var.planned_connectors, "people_directory")

  dwd_directory_scopes = [
    "https://www.googleapis.com/auth/admin.directory.user.readonly",
    "https://www.googleapis.com/auth/admin.directory.group.readonly",
    "https://www.googleapis.com/auth/admin.directory.group.member.readonly",
    "https://www.googleapis.com/auth/admin.directory.orgunit.readonly",
    "https://www.googleapis.com/auth/admin.directory.userschema.readonly",
    "https://www.googleapis.com/auth/directory.readonly",
  ]

  dwd_workspace_connector_scopes = {
    "google_mail"     = ["https://www.googleapis.com/auth/gmail.readonly"]
    "google_calendar" = ["https://www.googleapis.com/auth/calendar.readonly"]
    "google_drive"    = ["https://www.googleapis.com/auth/drive.readonly"]
    "google_chat" = [
      "https://www.googleapis.com/auth/chat.spaces.readonly",
      "https://www.googleapis.com/auth/chat.messages.readonly",
      "https://www.googleapis.com/auth/chat.memberships.readonly",
    ]
  }

  dwd_scopes = distinct(flatten([
    (local.dwd_workspace_enabled || local.dwd_people_directory_enabled) ? local.dwd_directory_scopes : [],
    local.dwd_workspace_enabled ? [
      for conn in ["google_mail", "google_calendar", "google_drive", "google_chat"] :
      local.dwd_workspace_connector_scopes[conn]
      if contains(var.workspace_connectors, conn)
    ] : [],
  ]))


  # Normalized optional parameters
  effective_sa_email  = trimspace(try(coalesce(var.sa_email), "")) != "" ? trimspace(var.sa_email) : null
  effective_folder_id = trimspace(try(coalesce(var.folder_id), "")) != "" ? trimspace(var.folder_id) : null
  effective_org_id    = local.effective_folder_id == null && trimspace(try(coalesce(var.org_id), "")) != "" ? trimspace(var.org_id) : null

  # Opinionated admin feature posture for Gemini Enterprise Search Engines
  opinionated_engine_features = {
    "skills"                               = "FEATURE_STATE_ON"
    "skill-sharing"                        = "FEATURE_STATE_ON"
    "skill-sharing-without-admin-approval" = "FEATURE_STATE_ON"
    "disable-projects"                     = "FEATURE_STATE_OFF"
    "disable-canvas"                       = "FEATURE_STATE_OFF"
    "model-selector"                       = "FEATURE_STATE_ON"
    "session-sharing"                      = "FEATURE_STATE_ON"
    "enable-end-user-sharing-with-groups"  = "FEATURE_STATE_ON"
    "speech-to-text"                       = "FEATURE_STATE_ON"
    "notebook-lm"                          = "FEATURE_STATE_ON"
    "no-code-agent-builder"                = "FEATURE_STATE_ON"
    "workflow-agents"                      = "FEATURE_STATE_ON"
    "agent-gallery"                        = "FEATURE_STATE_ON"
    "prompt-gallery"                       = "FEATURE_STATE_ON"
    "personalization-memory"               = "FEATURE_STATE_ON"
    "disable-agent-sharing"                = "FEATURE_STATE_OFF"
    "agent-sharing-without-admin-approval" = "FEATURE_STATE_ON"
    "disable-image-generation"             = "FEATURE_STATE_OFF"
    "disable-video-generation"             = "FEATURE_STATE_OFF"
    "disable-talk-to-content"              = "FEATURE_STATE_OFF"
    "disable-google-drive-upload"          = "FEATURE_STATE_OFF"
    "disable-onedrive-upload"              = "FEATURE_STATE_OFF"
    "disable-welcome-emails"               = "FEATURE_STATE_OFF"
    "mobile-app-access"                    = "FEATURE_STATE_OFF"
  }

  effective_engine_features = merge(
    var.admin_feature_profile == "opinionated" ? local.opinionated_engine_features : {},
    var.engine_features_override
  )
}

# 0. Provision GCP Projects per Customer Environment
resource "google_project" "projects" {
  for_each        = local.environments
  name            = substr("${var.customer_name} ${each.value.display_name}", 0, 30)
  project_id      = each.value.project_id
  folder_id       = local.effective_folder_id
  org_id          = local.effective_org_id
  billing_account = var.billing_account
  deletion_policy = contains(["prod", "production"], lower(each.key)) ? "PREVENT" : "DELETE"
}

# 1. Enable GCP Services per Customer Environment Project
resource "google_project_service" "services" {
  for_each           = local.project_services
  project            = each.value.project_id
  service            = each.value.service
  disable_on_destroy = false
}

# 1.5 Pre-create Discovery Engine Service Agent Identity
resource "google_project_service_identity" "discoveryengine_sa" {
  provider = google-beta
  for_each = local.environments
  project  = google_project.projects[each.key].project_id
  service  = "discoveryengine.googleapis.com"

  depends_on = [google_project_service.services]
}

# 1.6 Pre-create GEAP Governance Primary Service Agent Identities (when geap_governance_mode == "foundation")
resource "google_project_service_identity" "geap_sa" {
  provider = google-beta
  for_each = local.geap_service_identities
  project  = each.value.project_id
  service  = each.value.service

  depends_on = [google_project_service.services]
}

# Service Account Token Creator role for Discovery Engine Service Agent (required by native_cloud_identity)
resource "google_project_iam_member" "discoveryengine_sa_token_creator" {
  for_each = var.enable_people_directory_connector ? local.environments : {}
  project  = google_project.projects[each.key].project_id
  role     = "roles/iam.serviceAccountTokenCreator"
  member   = "serviceAccount:service-${google_project.projects[each.key].number}@gcp-sa-discoveryengine.iam.gserviceaccount.com"

  depends_on = [google_project_service_identity.discoveryengine_sa]
}


# Optional Provisioner Service Account IAM binding
resource "google_project_iam_member" "sa_discoveryengine_admin" {
  for_each = local.effective_sa_email != null ? local.environments : {}
  project  = google_project.projects[each.key].project_id
  role     = "roles/discoveryengine.admin"
  member   = "serviceAccount:${local.effective_sa_email}"

  depends_on = [google_project_service.services]
}

# 2. Configure Discovery Engine Location Identity Provider (GSuite IdP)
resource "google_discovery_engine_acl_config" "idp" {
  for_each = local.environments
  project  = google_project.projects[each.key].project_id
  location = var.location

  idp_config {
    idp_type = "GSUITE"
  }

  depends_on = [
    google_project_service.services,
    google_project_service_identity.discoveryengine_sa
  ]
}

# 3. Provision Cloud Identity User & Admin Groups
resource "google_cloud_identity_group" "users" {
  for_each     = local.environments
  display_name = "${var.customer_name} (${each.value.display_name}) Users"
  parent       = "customers/${var.workspace_customer_id}"

  group_key {
    id = "${var.customer_id}-${each.key}-users@${var.company_domain}"
  }

  labels = {
    "cloudidentity.googleapis.com/groups.discussion_forum" = ""
  }

  depends_on = [google_project_service.services]
}

resource "google_cloud_identity_group" "admins" {
  for_each     = local.environments
  display_name = "${var.customer_name} (${each.value.display_name}) Admins"
  parent       = "customers/${var.workspace_customer_id}"

  group_key {
    id = "${var.customer_id}-${each.key}-admins@${var.company_domain}"
  }

  labels = {
    "cloudidentity.googleapis.com/groups.discussion_forum" = ""
  }

  depends_on = [google_project_service.services]
}

# Grant Discovery Engine Admin Access to Customer Environment Admin Groups
resource "google_project_iam_member" "group_admins" {
  for_each = local.environments
  project  = google_project.projects[each.key].project_id
  role     = "roles/discoveryengine.admin"
  member   = "group:${google_cloud_identity_group.admins[each.key].group_key[0].id}"

  depends_on = [
    google_project_service.services,
    google_cloud_identity_group.admins
  ]
}

# Grant GEAP Governance & Topology Roles to Customer Environment Admin Groups (when geap_governance_mode == "foundation")
resource "google_project_iam_member" "group_admins_geap" {
  for_each = local.geap_admin_iam_bindings
  project  = each.value.project_id
  role     = each.value.role
  member   = "group:${google_cloud_identity_group.admins[each.value.env_key].group_key[0].id}"

  depends_on = [
    google_project_service.services,
    google_cloud_identity_group.admins
  ]
}

# 4. Provision Discovery Engine User Store with Auto-Registration
resource "google_discovery_engine_user_store" "default" {
  for_each                           = local.environments
  project                            = google_project.projects[each.key].project_id
  location                           = var.location
  user_store_id                      = "default_user_store"
  default_license_config             = lookup(var.license_config_names, each.key, null)
  enable_license_auto_register       = lookup(var.license_config_names, each.key, null) != null
  enable_expired_license_auto_update = lookup(var.license_config_names, each.key, null) != null

  depends_on = [
    google_project_service.services,
    google_discovery_engine_acl_config.idp
  ]
}

# 5. Provision Workspace & Third-Party Data Connectors per Customer Environment Project (Staged)
resource "google_discovery_engine_data_connector" "connectors" {
  for_each                     = local.environment_connectors
  project                      = each.value.project_id
  location                     = var.location
  collection_id                = each.value.collection_id
  collection_display_name      = "${each.value.display_name} Collection"
  data_source                  = each.value.data_source
  data_source_version          = each.value.data_source_version
  params                       = sensitive(local.connector_params[each.key])
  refresh_interval             = each.value.refresh_interval
  incremental_refresh_interval = each.value.incremental_refresh_interval
  sync_mode                    = each.value.sync_mode
  static_ip_enabled            = each.value.static_ip_enabled
  auto_run_disabled            = each.value.auto_run_disabled
  incremental_sync_disabled    = each.value.incremental_sync_disabled
  connector_modes              = each.value.connector_modes

  dynamic "entities" {
    for_each = each.value.entities
    content {
      entity_name = entities.value.entity_name
      params      = entities.value.params
    }
  }

  dynamic "destination_configs" {
    for_each = (
      each.value.connector == "slack" && contains(each.value.connector_modes, "FEDERATED")
      ? [{ key = "host_address", host = "https://mcp.slack.com" }]
      : (
        each.value.connector != "slack" && each.value.instance_uri != "" && (
          each.value.enable_actions ||
          contains(each.value.connector_modes, "FEDERATED") ||
          each.value.data_source == "jira_server" ||
          each.value.data_source == "confluence_server"
        )
        ? [{ key = "url", host = each.value.instance_uri }]
        : []
      )
    )
    content {
      key = destination_configs.value.key
      destinations {
        host = destination_configs.value.host
      }
    }
  }

  dynamic "action_config" {
    for_each = (each.value.enable_actions || ((each.value.connector == "slack" || each.value.connector == "hubspot") && contains(each.value.connector_modes, "FEDERATED"))) ? [1] : []
    content {
      create_bap_connection = true
      action_params         = sensitive(local.connector_action_params[each.key])
    }
  }

  dynamic "bap_config" {
    for_each = (each.value.enable_actions || (each.value.connector == "hubspot" && contains(each.value.connector_modes, "FEDERATED"))) ? [1] : []
    content {
      enabled_actions           = each.value.enable_actions ? each.value.enabled_actions : []
      supported_connector_modes = ["ACTIONS"]
    }
  }

  lifecycle {
    create_before_destroy = true
  }

  depends_on = [
    google_project_service.services,
    google_discovery_engine_acl_config.idp,
    google_project_service_identity.discoveryengine_sa
  ]
}

# 6. Provision Unified Gemini Enterprise Search App per Customer Environment Project
resource "google_discovery_engine_search_engine" "engines" {
  for_each          = (var.enable_connectors || var.enable_jira_connector || var.enable_confluence_connector || var.enable_slack_connector || var.enable_people_directory_connector || var.enable_hubspot_connector) ? local.environments : {}
  project           = google_project.projects[each.key].project_id
  location          = var.location
  collection_id     = "default_collection"
  engine_id         = "${var.customer_id}-${each.key}-search-engine"
  display_name      = "${var.customer_name} (${each.value.display_name}) Search App"
  industry_vertical = "GENERIC"
  app_type          = "APP_TYPE_INTRANET"
  features          = length(local.effective_engine_features) > 0 ? local.effective_engine_features : null

  data_store_ids = distinct(concat(
    flatten([
      for conn_key, conn in local.environment_connectors : [
        for entity in google_discovery_engine_data_connector.connectors[conn_key].entities :
        basename(entity.data_store)
        if try(trimspace(entity.data_store), "") != ""
      ]
      if conn.env_key == each.key
    ]),
    lookup(var.extra_data_store_ids, each.key, [])
  ))

  search_engine_config {
    search_tier                = "SEARCH_TIER_ENTERPRISE"
    required_subscription_tier = "SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT"
    search_add_ons             = ["SEARCH_ADD_ON_LLM"]
  }

  depends_on = [
    google_discovery_engine_data_connector.connectors
  ]
}

# 7. Grant End-User Search Access Scoped to the Engine
resource "google_discovery_engine_search_engine_iam_member" "users" {
  for_each      = (var.enable_connectors || var.enable_jira_connector || var.enable_confluence_connector || var.enable_slack_connector || var.enable_people_directory_connector || var.enable_hubspot_connector) ? local.environments : {}
  project       = google_project.projects[each.key].project_id
  location      = var.location
  collection_id = google_discovery_engine_search_engine.engines[each.key].collection_id
  engine_id     = google_discovery_engine_search_engine.engines[each.key].engine_id
  role          = "roles/discoveryengine.user"
  member        = "group:${google_cloud_identity_group.users[each.key].group_key[0].id}"
}

# 8. Provision Governed Gemini Enterprise Assistant
resource "google_discovery_engine_assistant" "default" {
  for_each           = (var.enable_connectors || var.enable_jira_connector || var.enable_confluence_connector || var.enable_slack_connector || var.enable_people_directory_connector || var.enable_hubspot_connector) ? local.environments : {}
  project            = google_project.projects[each.key].project_id
  location           = var.location
  collection_id      = google_discovery_engine_search_engine.engines[each.key].collection_id
  engine_id          = google_discovery_engine_search_engine.engines[each.key].engine_id
  assistant_id       = "default_assistant"
  display_name       = "${var.customer_name} Assistant"
  web_grounding_type = var.assistant_web_grounding_type

  generation_config {
    default_language = "en"
    system_instruction {
      additional_system_instruction = var.assistant_instructions
    }
  }

  lifecycle {
    ignore_changes = [
      customer_policy,
    ]
  }

  depends_on = [
    google_discovery_engine_search_engine.engines
  ]
}

# 9. Emit License Allocations Configuration as Single Source of Truth
resource "local_file" "license_allocations" {
  filename        = trimspace(var.license_allocations_path) != "" ? trimspace(var.license_allocations_path) : "${path.module}/config/license_allocations.json"
  file_permission = "0600"
  content = jsonencode({
    licensing_project = try(coalesce(var.billing_project, try(values(google_project.projects)[0].project_id, "")), "")
    billing_account   = var.billing_account
    license_config_id = var.license_config_id
    subscription_id   = var.subscription_id
    subscription_tier = var.subscription_tier
    location          = var.location
    allocations = [
      for k, env in local.environments : {
        project_id       = google_project.projects[k].project_id
        project_number   = google_project.projects[k].number
        environment      = k
        environment_name = env.display_name
        seat_count       = env.seat_count
        status           = "active"
      }
    ]
  })
}
