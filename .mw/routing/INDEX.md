# AI Routing Profiles — Index

| profile | requirements | preferences | tie_break |
|---|---|---|---|
| explore | min_context: 64000, internal_allowed: false | direct_source, low_cost, low_latency | endpoint_id alphabetical |
| plan | min_context: 128000, internal_allowed: false | direct_source, low_cost, low_latency | endpoint_id alphabetical |
| critique | min_context: 64000, internal_allowed: false | low_cost, low_latency, direct_source | endpoint_id alphabetical |
| code | min_context: 64000, internal_allowed: false | low_latency, low_cost, direct_source | endpoint_id alphabetical |
