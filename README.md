# Telegram to Mattermost Proxy Bot

This service forwards messages from public Telegram channels to Mattermost channels. It operates without Telegram authentication by parsing publicly available pages at t.me/s/{channel}.

## Features

The bot supports simultaneous subscription to multiple Telegram channels. Messages can be delivered in two modes: realtime, where each post appears immediately upon detection, or digest, which aggregates posts and sends a summary at configurable intervals. Configuration persists in SQLite across restarts. All management is performed via slash commands directly within Mattermost.

## Installation

### Create a Mattermost Bot Account

Navigate to System Console -> Integrations -> Bot Accounts and create a new bot. Assign a username such as tgproxy and securely store the generated Bot Access Token.

### Configure the Slash Command

In System Console -> Integrations -> Slash Commands, add a new command. Set the trigger word to tgproxy, the request URL to http://<your-bot-host>:8080/commands, and the method to POST. Save the Verification Token for later use.

Ensure the bot endpoint is reachable from your Mattermost server. If both services run on the same host, localhost:8080/commands is sufficient. For separate deployments, expose the bot via a public address or configure a reverse proxy such as nginx or Caddy.

### Environment Configuration

Copy .env.example to .env and edit the file to specify your Mattermost URL and the tokens obtained in the previous steps.

### Running the Service

For Docker-based deployment, execute docker compose up -d. If your network requires an HTTP proxy, pass the proxy configuration using environment variables in your docker-compose.yml file or via the .env file. Set HTTP_PROXY for HTTP traffic and HTTPS_PROXY for HTTPS traffic, using the format http://proxy-host:port. These variables are automatically picked up by the container and used for outgoing requests to Telegram and Mattermost.

For local execution, create a virtual environment, install dependencies from requirements.txt, and launch the application with python main.py. When running locally, export HTTP_PROXY or HTTPS_PROXY in your shell session before starting the bot if proxy support is required.

## Available Commands

Use /tgproxy add @channel to subscribe to a Telegram channel, and /tgproxy remove @channel to unsubscribe. The /tgproxy list command displays active subscriptions. Delivery mode is controlled via /tgproxy interval: set to 0 for realtime delivery or to a value in minutes for digest mode. Current configuration can be inspected with /tgproxy status, and /tgproxy help provides usage information.

## Environment Variables

MATTERMOST_URL and MATTERMOST_BOT_TOKEN are required and specify your Mattermost instance URL and bot authentication token respectively. SLASH_COMMAND_TOKEN is also required for verifying slash command requests. Optional variables include BOT_PORT (default 8080), DB_PATH (default data/bot.db), and REALTIME_POLL_INTERVAL (default 60 seconds), which control server binding, database location, and polling frequency. For proxy support, HTTP_PROXY and HTTPS_PROXY can be set to route outgoing requests through a corporate or custom proxy server.

## Architecture Overview

Incoming slash commands from Mattermost are handled by an aiohttp server, which routes requests to a command handler that interacts with the SQLite database. A scheduler component manages message delivery, branching into either realtime or digest pipelines. Both pipelines use a Telegram scraper that parses t.me/s/channel pages, then forward content via a Mattermost client—either posting immediately or batching messages for digest delivery.

## Limitations

The bot only supports public Telegram channels; private groups and direct messages are not accessible via the t.me/s/ endpoint. Since this endpoint exposes approximately the 20 most recent posts, rapid posting combined with a long polling interval may result in missed messages. Reducing REALTIME_POLL_INTERVAL mitigates this risk. Media attachments such as images and videos are not forwarded; only text content and a link to the original Telegram post are delivered.
