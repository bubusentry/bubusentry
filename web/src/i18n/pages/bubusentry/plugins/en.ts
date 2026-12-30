export default {
	bubu: {
		plugins: {
			authModes: {
				token_header: {
					label: 'Token Header (X-BubuSentry-Token)',
					description: 'Verify the shared secret via X-BubuSentry-Token or Authorization: Bearer header.',
				},
				token_query: {
					label: 'Token Query (?token=)',
					description: 'Verify the shared secret via the ?token= query parameter.',
				},
				hmac_sha256: {
					label: 'HMAC-SHA256 (X-BubuSentry-Signature)',
					description: 'Verify the request body HMAC-SHA256 signature via X-BubuSentry-Signature or X-Hub-Signature-256.',
				},
				none: {
					label: 'No Auth (Trusted Intranet Only)',
					description: 'Skip request authentication. Use only for isolated, trusted internal sources.',
				},
			},
			imProviders: {
				wecom: {
					label: 'WeCom UserID',
					shortLabel: 'WeCom',
					placeholder: 'Enter WeCom UserID (leave blank to unbind)',
				},
				feishu: {
					label: 'Feishu / Lark OpenID / UserID',
					shortLabel: 'Feishu',
					placeholder: 'e.g. ou_xxxxxxxx (leave blank to unbind)',
				},
				dingtalk: {
					label: 'DingTalk UserID',
					shortLabel: 'DingTalk',
					placeholder: 'Enter DingTalk UserID (leave blank to unbind)',
				},
			},
			integrations: {
				zabbix: {
					name: 'Zabbix',
					category: 'Infrastructure Monitoring',
					description: 'Supports Zabbix 5.x/6.x/7.x Webhook Media Type JSON payloads, problem/recovery states, severities, and tags.',
				},
				prometheus: {
					name: 'Prometheus Alertmanager',
					category: 'Cloud-Native Monitoring',
					description: 'Supports Alertmanager Webhook v4, automatically unpacking the alerts array and merging commonLabels and commonAnnotations.',
				},
				aliyun: {
					name: 'Alibaba Cloud Monitor 1.0 (CMS)',
					category: 'Cloud Monitoring',
					description: 'Supports Alibaba Cloud CMS 1.0 metric alerts (form / JSON, Token Query recommended) and system event subscriptions.',
				},
				aliyun_sls: {
					name: 'Alibaba Cloud SLS',
					category: 'Cloud Monitoring',
					description: 'Supports Alibaba Cloud SLS alert webhooks (built-in templates and raw JSON) with automatic severity mapping and deduplication.',
				},
				aliyun_arms: {
					name: 'Alibaba Cloud ARMS',
					category: 'Cloud Monitoring',
					description: 'Supports Alibaba Cloud ARMS and managed Prometheus alert callbacks with automatic standard label extraction.',
				},
				aliyun_cms2: {
					name: 'Alibaba Cloud Monitor 2.0 (Unified)',
					category: 'Cloud Monitoring',
					description: 'Supports Alibaba Cloud CMS 2.0 (unified CMS / SLS / ARMS, API 2024-03-30) webhooks with incident aggregation and custom templates.',
				},
				tencent: {
					name: 'Tencent Cloud Monitor',
					category: 'Public Cloud Monitoring',
					description: 'Supports Tencent Cloud Monitor webhook callbacks, extracting target info, policy details, dimensions, and recovery states.',
				},
				webhook: {
					name: 'Generic Webhook',
					category: 'Generic Protocol',
					description: 'Adapts any custom JSON monitoring or logging platform (Splunk, ELK, SkyWalking, etc.) with single or batch event unpacking.',
				},
			},
			notifications: {
				wecom_bot: {
					name: 'WeCom Group Bot (Webhook)',
					badge: 'Group Webhook',
					description: 'Outbound one-way Markdown notifications via a WeCom custom group webhook bot.',
					fields: {
						webhook_url: {
							label: 'WeCom Group Bot Webhook URL',
							placeholder: 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...',
						},
					},
				},
				wecom_aibot: {
					name: 'WeCom AI Bot (WebSocket)',
					badge: 'Bi-Directional WS',
					description: 'Uses WeCom WebSocket long connections with no public IP required. Supports proactive alert pushes, chat auto-discovery, and interactive acknowledge/resolve cards.',
					fields: {
						bot_id: {
							label: 'Bot ID',
							placeholder: 'Copy from WeCom Admin -> AI Bot -> API Long Connection',
						},
						secret: {
							label: 'Long Connection Secret',
							placeholder: 'Leave blank to keep existing secret',
						},
						chat_type: {
							label: 'Target Conversation Type',
							options: {
								'2': 'Group Chat (chat_type = 2)',
								'1': 'Direct Message (chat_type = 1)',
							},
						},
						chatid: {
							label: 'Target ChatID / UserID',
							placeholder: 'Discovered chatid for groups, or member userid for DMs',
							help: 'WeCom requires mentioning the bot in a group or sending a DM once before proactive pushes are permitted. Run the IM gateway to auto-discover sessions.',
						},
						msg_mode: {
							label: 'Message Style',
							options: {
								markdown: 'Markdown (compatible with all chats)',
								template_card: 'Interactive Template Card (acknowledge / resolve buttons)',
							},
						},
						ws_url: {
							label: 'WebSocket Endpoint',
							placeholder: 'wss://openws.work.weixin.qq.com',
							help: 'Keep the default endpoint for public cloud, or override with an internal gateway URL for private deployments.',
						},
						auto_reply_bind: {
							label: 'Auto-reply with ChatID when mentioned (for quick binding)',
						},
					},
				},
				feishu_ws: {
					name: 'Feishu / Lark Bot (WebSocket Cards)',
					badge: 'WebSocket Long-Conn',
					description: 'Uses Feishu enterprise app WebSocket connections (no public callback domain required) with auto war-room creation, interactive cards, and bot commands.',
					fields: {
						app_id: {
							label: 'Feishu App ID',
							placeholder: 'cli_xxxxxxxx',
						},
						app_secret: {
							label: 'Feishu App Secret',
						},
						chat_id: {
							label: 'Default Group chat_id',
							placeholder: 'oc_xxxxxxxxxxxxxxxx',
						},
						receive_id_type: {
							label: 'Recipient ID Type',
							options: {
								chat_id: 'Group Chat (chat_id)',
								open_id: 'User OpenID (open_id)',
								user_id: 'User ID (user_id)',
							},
						},
						api_base: {
							label: 'API Base URL (Lark compatible)',
							placeholder: 'https://open.feishu.cn',
						},
						capture_emoji_types: {
							label: 'Timeline Capture Emoji Types (Optional)',
							placeholder: 'PIN,OK',
							helpText: 'Comma-separated Feishu emoji types (default PIN) that capture a War Room message into the incident timeline.',
						},
					},
				},
				dingtalk_stream: {
					name: 'DingTalk Stream Bot (Interactive Cards)',
					badge: 'Stream Long-Conn',
					description: 'Uses DingTalk Stream long connections (no public domain required) for group/DM action cards, interactive cards, and war-room bot commands.',
					fields: {
						client_id: {
							label: 'AppKey / Client ID',
						},
						client_secret: {
							label: 'AppSecret / Client Secret',
						},
						robot_code: {
							label: 'RobotCode (defaults to Client ID)',
						},
						open_conversation_id: {
							label: 'Target Group openConversationId',
							placeholder: 'cidxxxxxxxx',
						},
						card_template_id: {
							label: 'Interactive Card Template ID',
							placeholder: 'Published cardTemplateId from DingTalk Card Platform',
							help: 'When configured, sends bi-directional interactive cards over Stream to write back incident actions; otherwise falls back to ActionCard.',
						},
						scene_group_template_id: {
							label: 'Scene Group Template ID (Optional)',
							placeholder: 'DingTalk Scene Group template_id',
							help: 'When configured, automatically creates dedicated DingTalk Scene Group war rooms with member sync, rename, and disband; leave blank to keep in-app or manually bound groups.',
						},
						api_base: {
							label: 'API Base URL',
						},
					},
				},
				slack_app: {
					name: 'Slack Bidirectional App (Block Kit + Socket/HTTP)',
					badge: 'Block Kit + Socket/HTTP',
					callbackLabel: 'Slack Callback URL',
					description: 'Native Slack App plugin supporting Block Kit interactive cards with in-place refresh, War Room channel create/invite/rename/archive, reaction capture, and Socket Mode / HTTP callbacks.',
					fields: {
						bot_token: {
							label: 'Bot User OAuth Token',
							placeholder: 'xoxb-xxxxxxxxxxxx',
						},
						app_token: {
							label: 'App-Level Token (Optional for Socket Mode)',
							placeholder: 'xapp-1-xxxxxxxxxxxx',
							help: 'When configured, run_im_gateway automatically opens a Slack Socket Mode WebSocket connection (no public domain required).',
						},
						signing_secret: {
							label: 'Signing Secret (Optional for HTTP Callbacks)',
						},
						channel_id: {
							label: 'Default Channel ID (Optional)',
							placeholder: 'C0123456789',
							help: 'Leave blank to send DMs automatically via conversations.open using bound Slack User IDs.',
						},
						warroom_is_private: {
							label: 'Create War Room Channels as Private',
						},
						capture_emoji_types: {
							label: 'Timeline Capture Emoji Types (Optional)',
							placeholder: 'pushpin,memo',
							help: 'Comma-separated Slack reaction emoji names (default pushpin) that capture a War Room message into the incident timeline; leave blank to disable.',
						},
						api_base: {
							label: 'Slack API Base URL',
							placeholder: 'https://slack.com/api',
						},
					},
				},
				wecom_app: {
					name: 'WeCom Enterprise App (DM & Interactive Cards)',
					badge: 'App & Callback',
					callbackLabel: 'WeCom Callback URL',
					description: 'Sends interactive cards and dedicated war-room messages via the WeCom Enterprise App API with auto group creation and callback actions.',
					fields: {
						corp_id: {
							label: 'CorpID',
						},
						agent_id: {
							label: 'AgentID',
						},
						corp_secret: {
							label: 'CorpSecret',
						},
						token: {
							label: 'Callback Verification Token',
						},
						encoding_aes_key: {
							label: 'Callback EncodingAESKey (43 chars)',
						},
						default_touser: {
							label: 'Default Recipients (when no responder is on-call)',
							placeholder: 'user1|user2',
						},
					},
				},
				dingtalk: {
					name: 'DingTalk Group Bot (Webhook)',
					badge: 'Group Webhook',
					description: 'Sends Markdown messages via a DingTalk custom group webhook bot with optional HMAC signing.',
					fields: {
						webhook_url: {
							label: 'Bot Webhook URL',
						},
						secret: {
							label: 'Signing Secret',
						},
					},
				},
				feishu: {
					name: 'Feishu / Lark Group Bot (Webhook)',
					badge: 'Group Webhook',
					description: 'Sends card notifications via a Feishu custom group webhook bot with optional signature verification.',
					fields: {
						webhook_url: {
							label: 'Bot Webhook URL',
						},
						secret: {
							label: 'Signing Secret',
						},
					},
				},
				email: {
					name: 'SMTP Email',
					badge: 'SMTP Email',
					description: 'Standard SMTP/SSL/TLS email delivery supporting responder email addresses and default recipient lists.',
					fields: {
						smtp_host: {
							label: 'SMTP Host',
							placeholder: 'smtp.example.com',
						},
						smtp_port: {
							label: 'SMTP Port',
						},
						smtp_user: {
							label: 'SMTP Username',
						},
						smtp_password: {
							label: 'SMTP Password / App Password',
						},
						default_recipients: {
							label: 'Default Recipients (comma-separated)',
							placeholder: 'oncall1.example,oncall2.example',
						},
					},
				},
				webhook: {
					name: 'Custom Outbound Webhook',
					badge: 'Generic Protocol',
					description: 'Generic HTTP webhook delivery with customizable HTTP method, Authorization header, and Jinja2 templates.',
					fields: {
						webhook_url: {
							label: 'Webhook Target URL',
						},
						authorization: {
							label: 'Authorization Header',
							placeholder: 'Bearer ...',
						},
					},
				},
				sms: {
					name: 'SMS Escalation (Alibaba / Tencent / HTTP)',
					badge: 'SMS Alert',
					description: 'Supports Alibaba Cloud SMS, Tencent Cloud SMS, and custom HTTP SMS gateways, and can be reused for mobile login verification codes.',
					fields: {
						provider: {
							label: 'SMS Provider',
							options: {
								generic_http: 'Generic Enterprise HTTP SMS Gateway',
								aliyun: 'Alibaba Cloud SMS (Dysmsapi)',
								tencent: 'Tencent Cloud SMS',
							},
						},
						endpoint: {
							label: 'Gateway URL / Endpoint',
							placeholder: 'Leave blank to use provider default',
						},
						access_key_id: {
							label: 'AccessKeyId / SecretId',
						},
						access_key_secret: {
							label: 'AccessKeySecret / Token',
						},
						sign_name: {
							label: 'SMS Signature (SignName)',
						},
						template_code: {
							label: 'Template Code / ID',
						},
						sdk_app_id: {
							label: 'Tencent Cloud SdkAppId',
						},
						fallback_mobiles: {
							label: 'Fallback Mobile Numbers (comma-separated)',
							placeholder: '13800138000,13900139000',
						},
					},
				},
				voice_call: {
					name: 'Voice Call Escalation (Alibaba / Tencent / HTTP)',
					badge: 'Voice Escalation',
					callbackLabel: 'DTMF Callback URL',
					description: 'High-urgency TTS voice calls for P0/P1 incidents with DTMF keypad actions (press 1 to acknowledge, press 2 to resolve).',
					fields: {
						provider: {
							label: 'Voice Provider',
							options: {
								generic_http: 'Generic Enterprise HTTP Voice Gateway',
								aliyun: 'Alibaba Cloud Voice (Dyvmsapi)',
								tencent: 'Tencent Cloud Voice (VMS)',
							},
						},
						endpoint: {
							label: 'Gateway URL / Endpoint',
							placeholder: 'Leave blank to use provider default',
						},
						access_key_id: {
							label: 'AccessKeyId / SecretId',
						},
						access_key_secret: {
							label: 'AccessKeySecret / Token',
						},
						tts_code: {
							label: 'TTS Voice Template ID',
						},
						called_show_number: {
							label: 'Caller Display Number',
						},
						sdk_app_id: {
							label: 'Tencent Cloud VoiceSdkAppid',
						},
						callback_token: {
							label: 'DTMF Callback Auth Token',
						},
						fallback_mobiles: {
							label: 'Fallback Phone Numbers (comma-separated)',
						},
					},
				},
			},
			aiops: {
				openai_compatible: {
					name: 'OpenAI-Compatible LLM',
					description: 'Standard OpenAI Chat Completions protocol compatible with OpenAI, DeepSeek, Qwen, Zhipu, SiliconFlow, and self-hosted vLLM / Ollama.',
					fields: {
						base_url: {
							label: 'API Base URL',
							placeholder: 'https://api.deepseek.com/v1',
						},
						model: {
							label: 'Model Identifier',
							placeholder: 'deepseek-chat / gpt-4o-mini / qwen-plus',
						},
						api_key: {
							label: 'API Key (optional for local Ollama)',
							placeholder: 'sk-...',
						},
						extra_headers: {
							label: 'Extra Headers',
						},
					},
				},
				anthropic: {
					name: 'Anthropic Claude',
					description: 'Native Anthropic Messages API integration supporting official or proxied Claude Sonnet, Opus, and Haiku models.',
					fields: {
						base_url: {
							label: 'API Base URL',
							placeholder: 'https://api.anthropic.com/v1',
						},
						model: {
							label: 'Model Identifier',
							placeholder: 'claude-3-5-sonnet-latest',
						},
						api_key: {
							label: 'Anthropic API Key',
							placeholder: 'sk-ant-...',
						},
						anthropic_version: {
							label: 'API Version',
							placeholder: '2023-06-01',
						},
					},
				},
				dify_workflow: {
					name: 'Dify Workflow / Chatflow',
					description: 'Invokes self-hosted Dify workflows or chatflows to reuse internal CMDB, RAG, and SOP orchestration.',
					fields: {
						base_url: {
							label: 'Dify API Base URL',
							placeholder: 'https://dify.internal.example.com/v1',
						},
						api_key: {
							label: 'Dify App API Key',
							placeholder: 'app-...',
						},
						app_mode: {
							label: 'Application Mode',
							options: {
								workflow: 'Workflow (/workflows/run)',
								chat: 'Chatflow / Agent (/chat-messages)',
							},
						},
						input_var_name: {
							label: 'Workflow Input Variable (default: prompt)',
							placeholder: 'prompt',
						},
						output_var_name: {
							label: 'Workflow Output Variable (auto-detect if blank)',
							placeholder: 'text / answer / result',
						},
						user_id: {
							label: 'Caller User Identifier',
							placeholder: 'bubusentry-sre',
						},
					},
				},
				custom_http_agent: {
					name: 'Custom HTTP Agent Gateway',
					description: 'Generic JSON webhook protocol for FastGPT, Coze, LangServe, or in-house SRE agents with JMESPath output extraction.',
					fields: {
						endpoint_url: {
							label: 'Agent Endpoint URL',
							placeholder: 'https://sre-agent.internal.example.com/api/diagnose',
						},
						api_key: {
							label: 'Bearer Token / API Key',
							placeholder: 'Enter authentication token',
						},
						output_path: {
							label: 'Response Text JMESPath',
							placeholder: 'content / data.answer / choices[0].message.content',
						},
						extra_headers: {
							label: 'Extra Headers',
						},
					},
				},
			},
			cmdb: {
				generic_http_cmdb: {
					name: 'Generic HTTP / REST CMDB',
					description: 'Pulls host, container, or application assets from any JSON REST API with pagination, token auth, and JMESPath field mapping.',
					fields: {
						assets_url: {
							label: 'Assets Endpoint URL',
							placeholder: 'https://cmdb.corp.local/api/v1/assets',
						},
						method: {
							label: 'HTTP Method',
							options: {
								GET: 'GET',
								POST: 'POST',
							},
						},
						authorization: {
							label: 'Authorization Header',
							placeholder: 'Bearer xxx',
						},
						items_path: {
							label: 'Asset Array JSON Path',
							placeholder: 'data / results / data.items',
						},
						id_field: {
							label: 'Unique ID Field',
							placeholder: 'id / asset_id / uuid',
						},
						name_field: {
							label: 'Asset Name Field',
							placeholder: 'hostname / name',
						},
						ip_field: {
							label: 'Primary IP Field',
							placeholder: 'ip / private_ip / primary_ip',
						},
						hostname_field: {
							label: 'Hostname Field',
							placeholder: 'hostname / fqdn',
						},
						page_param: {
							label: 'Page Number Parameter',
							placeholder: 'page',
						},
						page_size_param: {
							label: 'Page Size Parameter',
							placeholder: 'page_size',
						},
						page_size: {
							label: 'Page Size',
							placeholder: '200',
						},
					},
				},
				blueking_cmdb: {
					name: 'BlueKing CMDB (bk-cmdb)',
					description: 'Supports BlueKing PaaS gateway (ESB / APIGW) and direct open-source bk-cmdb (CC v3 API) sync for hosts and business topology.',
					fields: {
						api_mode: {
							label: 'Protocol Mode',
							options: {
								esb: 'BlueKing PaaS Gateway (ESB / APIGW)',
								direct_v3: 'Direct Open-Source bk-cmdb (CC v3 API)',
							},
						},
						api_base: {
							label: 'CMDB / Gateway URL',
							placeholder: 'https://bkapi.corp.local/api/c/compapi/v2/cc',
						},
						bk_app_code: {
							label: 'App Code (bk_app_code)',
							placeholder: 'Required for ESB / APIGW mode',
						},
						bk_app_secret: {
							label: 'App Secret (bk_app_secret)',
							placeholder: 'Required for ESB / APIGW mode',
						},
						bk_username: {
							label: 'Username (bk_username)',
							placeholder: 'admin',
						},
						bk_supplier_account: {
							label: 'Supplier Account (bk_supplier_account)',
							placeholder: '0',
						},
						bk_biz_id: {
							label: 'Business ID (bk_biz_id)',
							placeholder: 'Leave blank to sync all hosts',
						},
					},
				},
				netbox: {
					name: 'NetBox DCIM / IPAM',
					description: 'Syncs physical devices and virtual machines from NetBox REST API including site, rack, role, and tenant attributes.',
					fields: {
						api_base: {
							label: 'NetBox Base URL',
							placeholder: 'https://netbox.corp.local',
						},
						api_token: {
							label: 'NetBox API Token',
							placeholder: 'Read-only NetBox API Token',
						},
						sync_scope: {
							label: 'Sync Resource Scope',
							options: {
								both: 'Devices & Virtual Machines',
								devices: 'Devices Only (dcim/devices)',
								vms: 'Virtual Machines Only (virtualization/virtual-machines)',
							},
						},
						site_slug: {
							label: 'Filter by Site (site slug)',
							placeholder: 'Leave blank to sync all sites',
						},
					},
				},
				veops_cmdb: {
					name: 'VeOps CMDB',
					description: 'Incrementally pulls specified CI types from open-source VeOps CMDB search API with native SHA1 signing or token auth.',
					fields: {
						api_base: {
							label: 'VeOps Base URL',
							placeholder: 'https://cmdb.corp.local',
						},
						ci_type: {
							label: 'CI Model Type (ci_type)',
							placeholder: 'server / vserver / host / project',
						},
						api_key: {
							label: 'API Key / Access Token',
							placeholder: 'Enter API Key or Access Token',
						},
						api_secret: {
							label: 'API Secret (Native SHA1 Signing)',
							placeholder: 'Auto-signs requests when provided',
						},
						query: {
							label: 'Additional Filter Query (q)',
							placeholder: '_type:server,env:prod',
						},
					},
				},
			},
			identity: {
				wecom_directory: {
					name: 'WeCom (Directory Sync / SSO / Login Code)',
					description: 'Syncs departments and members via a WeCom Enterprise App Secret and AgentID, binds WeCom accounts, and supports QR SSO and login codes.',
					fields: {
						corp_id: {
							label: 'CorpID',
							placeholder: 'wwxxxxxxxxxxxxxxxx',
						},
						corp_secret: {
							label: 'Enterprise App Secret',
							placeholder: 'Enter WeCom enterprise app secret',
						},
						agent_id: {
							label: 'Enterprise App AgentID',
							placeholder: '1000002',
						},
						root_dept_id: {
							label: 'Root Department ID',
							placeholder: 'Leave blank to use app visibility scope',
						},
						sso_mode: {
							label: 'SSO Login Mode',
							options: {
								wwlogin: 'Desktop QR Code SSO (wwlogin)',
								oauth2_privateinfo: 'In-App WeCom OAuth2 (snsapi_privateinfo)',
							},
						},
						sso_redirect_uri: {
							label: 'Custom SSO Callback URL',
							placeholder: 'https://alert.example.com/',
						},
						api_base: {
							label: 'WeCom API Base URL',
							placeholder: 'https://qyapi.weixin.qq.com',
						},
					},
				},
				feishu_directory: {
					name: 'Feishu / Lark (Directory Sync / SSO / Login Code)',
					description: 'Syncs department trees and members from Feishu Contacts, binds Feishu accounts, and supports OAuth2 SSO and bot login codes.',
					fields: {
						app_id: {
							label: 'App ID',
							placeholder: 'cli_xxxxxxxxxxxxxxxx',
						},
						app_secret: {
							label: 'App Secret',
							placeholder: 'Enter Feishu app secret',
						},
						root_dept_id: {
							label: 'Root Department ID',
							placeholder: '0',
						},
						sso_redirect_uri: {
							label: 'Custom SSO Callback URL',
							placeholder: 'https://alert.example.com/',
						},
						api_base: {
							label: 'Open Platform API Base URL',
							placeholder: 'https://open.feishu.cn',
						},
					},
				},
				dingtalk_directory: {
					name: 'DingTalk (Directory Sync / SSO / Login Code)',
					description: 'Syncs departments and members from DingTalk, binds DingTalk accounts, and supports OAuth2 SSO and work notification login codes.',
					fields: {
						app_key: {
							label: 'AppKey / ClientId',
							placeholder: 'dingxxxxxxxxxxxxxxxx',
						},
						app_secret: {
							label: 'AppSecret / Secret',
							placeholder: 'Enter DingTalk app secret',
						},
						agent_id: {
							label: 'App AgentId',
							placeholder: 'Enter app AgentId',
						},
						root_dept_id: {
							label: 'Root Department ID',
							placeholder: '1',
						},
						sso_redirect_uri: {
							label: 'Custom SSO Callback URL',
							placeholder: 'https://alert.example.com/',
						},
						api_base: {
							label: 'Open Platform API Base URL',
							placeholder: 'https://oapi.dingtalk.com',
						},
					},
				},
				generic_http_directory: {
					name: 'Generic HTTP / REST Directory (HR / IAM)',
					description: 'Connects to internal HR, IAM, IDaaS, or custom directory HTTP JSON APIs with configurable paths, auth headers, and code webhooks.',
					fields: {
						departments_url: {
							label: 'Departments Endpoint URL',
							placeholder: 'https://iam.corp.local/api/departments',
						},
						users_url: {
							label: 'Users Endpoint URL',
							placeholder: 'https://iam.corp.local/api/users',
						},
						authorization: {
							label: 'Authorization Header',
							placeholder: 'Bearer xxx',
						},
						departments_data_path: {
							label: 'Departments Array JSON Path',
							placeholder: 'data / items',
						},
						users_data_path: {
							label: 'Users Array JSON Path',
							placeholder: 'data / items',
						},
						im_profile_field_override: {
							label: 'Backfill External IM Identity',
							options: {
								__empty__: 'Do not backfill IM identity',
								wecom: 'Backfill to WeCom UserID',
								feishu: 'Backfill to Feishu OpenID / UserID',
								dingtalk: 'Backfill to DingTalk UserID',
							},
						},
						login_code_webhook_url: {
							label: 'Login Code Delivery Webhook',
							placeholder: 'https://iam.corp.local/hooks/login-code',
						},
					},
				},
				ldap_directory: {
					name: 'LDAP / Active Directory',
					description: 'Syncs organizational units (OUs) and user accounts from OpenLDAP or Microsoft Active Directory for self-hosted environments.',
					fields: {
						server_uri: {
							label: 'LDAP Server URI',
							placeholder: 'ldaps://ad.corp.local:636',
						},
						bind_dn: {
							label: 'Bind DN',
							placeholder: 'cn=readonly,dc=corp,dc=local',
						},
						bind_password: {
							label: 'Bind Password',
							placeholder: 'Enter read-only bind password',
						},
						base_dn: {
							label: 'Base DN',
							placeholder: 'dc=corp,dc=local',
						},
						dept_filter: {
							label: 'Department Filter',
						},
						user_filter: {
							label: 'User Filter',
						},
						uid_attr: {
							label: 'Username Attribute',
						},
						name_attr: {
							label: 'Display Name Attribute',
						},
						mobile_attr: {
							label: 'Mobile Attribute',
						},
						email_attr: {
							label: 'Email Attribute',
						},
					},
				},
			},
			openplatform: {
				generic_webhook: {
					name: 'Generic Event Webhook',
					description: 'Delivers real-time incident and alert events to any HTTP/HTTPS endpoint with HMAC-SHA256 signing, custom headers, and Jinja2 templates.',
					fields: {
						url: {
							label: 'Target Callback URL',
							placeholder: 'https://itsm.example.com/hooks/bubusentry',
						},
						method: {
							label: 'HTTP Method',
							options: {
								POST: 'POST',
								PUT: 'PUT',
							},
						},
						secret: {
							label: 'Signing Secret (HMAC-SHA256)',
							placeholder: 'Adds X-BubuSentry-Signature header when set',
						},
						custom_headers: {
							label: 'Custom Headers',
							placeholder: 'Authorization / X-Tenant-Id',
						},
						payload_template: {
							label: 'Custom JSON Template (Jinja2)',
							placeholder: 'Leave blank to send standard JSON event envelope',
						},
					},
				},
				jira: {
					name: 'Jira Issue Sync',
					description: 'Automatically creates a Jira issue on incident creation and syncs subsequent acknowledge, reassign, and resolve updates as comments.',
					fields: {
						base_url: {
							label: 'Jira Site URL',
							placeholder: 'https://your-site.atlassian.net',
						},
						email: {
							label: 'Jira Account Email',
							placeholder: 'Enter Jira account email',
						},
						api_token: {
							label: 'Jira API Token',
							placeholder: 'Atlassian API Token',
						},
						project_key: {
							label: 'Target Project Key',
							placeholder: 'OPS',
						},
						issue_type: {
							label: 'Issue Type',
							placeholder: 'Incident / Bug / Task',
						},
					},
				},
				jenkins_job: {
					name: 'Jenkins Job Automation',
					description: 'Triggers parameterized Jenkins build jobs automatically when matching alerts or incidents fire (such as cleanup, restart, or scaling).',
					fields: {
						job_url: {
							label: 'Jenkins Job URL',
							placeholder: 'https://jenkins.example.com/job/auto-heal',
						},
						username: {
							label: 'Jenkins Username',
							placeholder: 'sre-bot',
						},
						api_token: {
							label: 'Jenkins API Token',
							placeholder: 'Enter user API Token',
						},
						job_token: {
							label: 'Job Trigger Token',
							placeholder: 'Enter remote build token',
						},
						extra_params: {
							label: 'Extra Build Parameters',
							placeholder: 'ACTION=clean_disk',
						},
					},
				},
				gitlab_pipeline: {
					name: 'GitLab CI Pipeline',
					description: 'Triggers rollback, diagnostics, or remediation pipelines via a GitLab Pipeline Trigger Token and stores the pipeline URL.',
					fields: {
						base_url: {
							label: 'GitLab URL',
							placeholder: 'https://gitlab.example.com',
						},
						project_id: {
							label: 'Project ID',
							placeholder: '1024',
						},
						ref: {
							label: 'Target Branch / Tag (ref)',
							placeholder: 'main',
						},
						trigger_token: {
							label: 'Pipeline Trigger Token',
							placeholder: 'glptt-...',
						},
						extra_variables: {
							label: 'Extra Pipeline Variables',
							placeholder: 'RUNBOOK=restart_service',
						},
					},
				},
			},
			outboundEventGroups: {
				incident: 'Incident Lifecycle',
				alert: 'Alert Lifecycle',
			},
			outboundEvents: {
				incident_created: 'Incident Created',
				incident_acknowledged: 'Incident Acknowledged',
				incident_unacked: 'Incident Unacknowledged',
				incident_reassigned: 'Incident Reassigned',
				incident_snoozed: 'Incident Snoozed',
				incident_woken: 'Incident Woken',
				incident_commented: 'Incident Commented',
				incident_merged: 'Incident Merged',
				incident_resolved: 'Incident Resolved',
				incident_reopened: 'Incident Reopened',
				alert_created: 'Alert Triggered',
				alert_handled: 'Alert Handled',
				alert_closed: 'Alert Closed',
				alert_resolved: 'Alert Auto-Resolved',
			},
			apiKeyScopes: {
				alerts_read: {
					label: 'Alerts Read',
					group: 'Alerts & Incidents',
					desc: 'Query live alerts, label facets, and activity records',
				},
				alerts_write: {
					label: 'Alerts Triage',
					group: 'Alerts & Incidents',
					desc: 'Handle, monitor, ignore, close alerts and manage labels (includes read)',
				},
				incidents_read: {
					label: 'Incidents Read',
					group: 'Alerts & Incidents',
					desc: 'Query incidents, timelines, and linked alerts',
				},
				incidents_write: {
					label: 'Incident Response',
					group: 'Alerts & Incidents',
					desc: 'Create, acknowledge, reassign, snooze, resolve, comment, and merge incidents (includes read)',
				},
				changes_read: {
					label: 'Changes Read',
					group: 'Alerts & Incidents',
					desc: 'Query deployment, configuration, and infrastructure change events',
				},
				changes_write: {
					label: 'Changes Ingest',
					group: 'Alerts & Incidents',
					desc: 'Report CI/CD deployment and configuration change events (includes read)',
				},
				silences_read: {
					label: 'Silences Read',
					group: 'Alert Governance',
					desc: 'View silence suppression rules',
				},
				silences_write: {
					label: 'Silences Manage',
					group: 'Alert Governance',
					desc: 'Create or update silence windows before CI/CD releases (includes read)',
				},
				oncall_read: {
					label: 'On-Call Read',
					group: 'On-Call & Analytics',
					desc: 'Query current responders, schedules, and escalation policies',
				},
				oncall_write: {
					label: 'On-Call Manage',
					group: 'On-Call & Analytics',
					desc: 'Create or edit schedules, overrides, and service calendars (includes read)',
				},
				statuspage_read: {
					label: 'Status Pages Read',
					group: 'Status Pages',
					desc: 'Query status pages, service components, and public notices',
				},
				statuspage_write: {
					label: 'Status Pages Manage',
					group: 'Status Pages',
					desc: 'Publish or update public notices and component statuses (includes read)',
				},
				analytics_read: {
					label: 'Analytics Read',
					group: 'On-Call & Analytics',
					desc: 'Fetch noise reduction ratio, MTTA/MTTR, top noisy alerts, and SLA metrics',
				},
				integrations_read: {
					label: 'Integrations Read',
					group: 'Workspace Configuration',
					desc: 'View workspace alert sources and dry-run logs',
				},
				config_read: {
					label: 'Workspace Config Read',
					group: 'Workspace Configuration',
					desc: 'View routing, inhibit, drop, enrichment, heartbeat, topology, notification, and AI configs',
				},
				config_write: {
					label: 'Workspace Config Manage (High Risk)',
					group: 'Workspace Configuration',
					desc: 'Read and modify routing, inhibit, drop, enrichment, heartbeat, topology, notification, status page, and outbound configs',
				},
			},
			aiopsBuiltinTools: {
				query_related_alerts: {
					label: 'Query Related Alerts',
					description: 'Queries recent live alerts in the workspace by host, service, label key/value, or keyword to spot cascading storms.',
				},
				query_recent_changes: {
					label: 'Query Recent CI/CD Changes',
					description: 'Queries recent deployment, configuration, and infrastructure changes in the workspace to detect change-induced incidents.',
				},
				query_cmdb_asset: {
					label: 'Query Local CMDB Assets',
					description: 'Looks up synced CMDB asset records by IP, hostname, or application keyword (owner, rack, cluster, and raw attributes).',
				},
				search_runbooks: {
					label: 'Search Runbooks',
					description: 'Searches workspace SRE runbooks and mitigation SOPs by keyword or category.',
				},
				search_similar_postmortems: {
					label: 'Search Similar Postmortems',
					description: 'Searches historical postmortems and resolved incidents to reuse prior root-cause findings and remediation steps.',
				},
				get_incident_timeline: {
					label: 'Get Incident Timeline',
					description: 'Fetches recent timeline events, responder notes, and linked alert summaries by incident ID or incident number.',
				},
			},
		},
	},
};
