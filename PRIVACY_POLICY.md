# LinRen Terminal Privacy Policy (Draft)

> **Draft — pending owner review. Do not treat this as an approved or complete policy.**
> Developer contact, effective date, retention details, and a complete inventory of
> network services still require confirmation.

## Data handled on the device

The app stores settings, configured API credentials, chat session metadata, and
chat text in Android app-private storage. The current native configuration store
uses `SharedPreferences` in private mode; the API key is not encrypted by this
app-specific store. App files and the bundled Linux runtime are kept in the
app's private files area. Clearing app data or uninstalling the app may remove
these local items.

The app's local agent can read or write files in its managed workspace when
requested by the user. Prompts or workspace content selected for an AI task may
be sent to the configured model service.

## Network services and third parties

When AI features are used, request content and the configured API credential are
sent to the selected OpenAI-compatible provider. The provider's own collection,
retention, and use of that information are governed by its terms and privacy
policy, not this app. A user-configured endpoint must be reviewed before use.
Remote AI endpoints are required to use HTTPS by the app's local proxy; HTTP is
limited to loopback development endpoints. User-configured remote search
endpoints are also required to use HTTPS. When GitHub content is fetched, the
configured GitHub token is sent only to a GitHub host; proxy mirrors do not
receive that token.

The app has Internet and network-state permissions and can contact services
needed for user-selected model, plugin, and runtime operations. The exact
third-party endpoint inventory and any service-side logs are **pending
confirmation**. No statement about analytics, telemetry, or server-side
retention is made by this draft.

## Device permissions

Previewed web content may request camera, microphone, or location access. Android
runtime permission prompts are used where required; access depends on the
permission granted by the user and the feature being used. The complete handling
and retention of any resulting media or location data require owner review.

## Security, retention, and choices

Credentials and chat history are stored locally in app-private storage, but the
current configuration store does not encrypt API keys itself. Use a provider
over HTTPS, do not enter credentials into an untrusted endpoint, and remove
credentials from settings when no longer needed. Provider-side deletion and
retention controls are determined by that provider.

The app's precise retention periods, data deletion process, privacy contact, and
any applicable user rights are **pending confirmation**. Do not rely on this
draft as a statement that all data flows or third-party components have been
fully audited.

## Contact and effective date

- Developer / privacy contact: **待确认**
- Effective date: **待确认**
