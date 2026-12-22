<?php
/*
  PW Hub control panel: configuration defaults.

  Copy this file to panel-config.php next to it and change what differs for your install. index.php and
  api.php read this file first and then panel-config.php on top of it (key by key; a list such as
  link_cards is replaced whole), once per request, with no extra hub call. Without a panel-config.php the
  panel runs on these defaults.

  Nothing in here is a secret: the hub token lives server-side in data/panel/panel.json. The browser gets
  owner, worker_name, server_name, brand, timezone_label, names, links, fleet and modules in the page
  itself (a JSON block cp.js reads), so keep it that way.
*/

return [
    // Who answers the panel's questions: shown in log lines and hub events ("switched on by <owner>").
    'owner'          => 'the owner',
    // The hub worker client that runs background jobs (hub_worker.py's client name): slots, heartbeats, lanes.
    'worker_name'    => 'worker',
    // The machine the hub runs on: the Services card, the fleet map, eval start times.
    'server_name'    => 'hub server',
    // The hub's own host name (documentation only: the panel builds every API URL relative to its own path).
    'hub_host'       => 'hub.example.com',
    // The product name in "needs <brand> 1.16" and similar notes.
    'brand'          => 'PW Hub',
    // <title>, and the header: "<heading> <span><heading_sub></span>".
    'title'          => 'PW Hub',
    'heading'        => 'PW',
    'heading_sub'    => '/ hub',
    // The hub server's clock: downtime evals start at a HH:MM on this clock. timezone is an IANA name kept
    // for reference; timezone_label is what the panel says ("hub server time, UTC").
    'timezone'       => 'UTC',
    'timezone_label' => 'UTC',

    // Names of the services around the hub, as the panel writes them.
    'names' => [
        'ledger'         => 'the ledger',
        'archive'        => 'the archive',     // where a purged thread's history goes first
        'chat_sync'      => 'the chat sync extension',   // the browser extension that files chats into threads
        'exchange'       => 'the message desk',    // modules.exchange
        'exchange_short' => 'message desk',
        'fleet'       => 'fleet monitor',        // modules.fleet
    ],

    // Outbound URLs the panel builds on.
    'links' => [
        'exchange'    => '',                   // the message desk's base URL (ends in /): /approve/<id> and /desk are under it
        'console'     => '',                   // the Claude console's base URL, ending in / (modules.console): its api.php and
                                               // "#<conversation>" links. '' = no console links
        'claude_chat' => 'https://claude.ai/chat/',   // a synced chat's link: this + its uuid
    ],

    // The Links card, after "Hub threads": title, sub line, href, new_tab (opens in a new tab), and module (the
    // card shows only while that module is on). Empty: the card holds Hub threads only. For example
    // ['title' => 'Claude console', 'sub' => 'full screen', 'href' => '/console/', 'module' => 'console'].
    'link_cards' => [],

    // Fleet map (modules.fleet): an optional fixed node, labelled pin_name, is the device whose name matches
    // pin_match (a JavaScript regular expression, case-insensitive). pin_match '' leaves that node out.
    'fleet' => [
        'pin_name'  => '',
        'pin_match' => '',
    ],

    // Optional parts of the panel. Off: the card, tab or block is not rendered, cp.js does not fetch or draw it,
    // and api.php neither calls the hub for it nor loads its include; its own actions answer "module off".
    'modules' => [
        'exchange'    => false,   // message desk proposals waiting on you (hub exchange/pending), the message desk link card
        'fleet'    => false,   // the fleet map from a device table: needs your own device-table integration
        'home_builds' => false,   // reserved: the panel has no home-builds block yet
        'atlas'       => false,   // the systems map link card
        'console'     => false,   // the Claude console card and tab, the API spend KPI; needs links.console set
        'transmitters' => false,  // reserved: the panel has no transmitters block yet
        'infra_gate'  => false,   // infra-gate jobs (DNS / firewall approvals) get their own tag and gate rows
        'evals'       => false,   // downtime evals: the scoreboard under Roles and the settings in the console agent tile
        'chat_sync'   => false,   // the chat registry in Threads (hub chats, the review pile, chat links)
    ],
];
