# Nura — your AI thinking partner

A lightweight, bring-your-own-key AI chat workspace. Use OpenAI, Anthropic, Google Gemini, OpenRouter, or AgentRouter, choose any model your account can access, and optionally add custom instructions. Conversations are saved in the browser; API keys are stored only in session storage for the current browser tab.

## Run

Requires Python 3.9 or newer; no packages to install.

```sh
python3 server.py
```

Open `http://localhost:8080`, choose **Connect API**, select your provider, paste a key and select a model. Set `PORT` to use a different port. Provider API access and billing are managed by the provider, not Nura. Sending a message sends the conversation and custom instructions to the selected provider. The app needs outbound access to that provider's API. For AgentRouter, enter an exact model ID from its model status page. Claude-prefixed models use the Anthropic Messages endpoint; other models use Chat Completions. AgentRouter may restrict browser clients or availability, so direct access is not guaranteed.

## Privacy and deployment

By default, requests go directly from your browser to the selected provider. You can instead choose server relay in settings; then the key travels to this app’s server and on to the selected provider. The server does not intentionally save it. Direct access depends on your provider and browser allowing cross-origin requests; server relay requires outbound network access from the server. It stays in browser session storage until the tab/session ends or you remove it in settings. Conversation history and custom instructions are stored in browser local storage, so do not use a shared browser for sensitive conversations. Use HTTPS when accessing this over a network and run it only on a trusted server: anyone controlling the server can read requests and keys. The included server has no user authentication or rate limiting and is intended for personal use, not a public multi-user deployment.

The existing `kidase/` project is independent and unchanged.
