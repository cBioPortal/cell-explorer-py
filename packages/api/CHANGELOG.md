# CHANGELOG

<!-- version list -->

## v0.18.0 (2026-12-17)

### Bug Fixes

- **api**: A draft's value map doesn't call live values orphaned
  ([`e950bdc`](https://github.com/cBioPortal/cell-explorer-py/commit/e950bdc3166d7fa29c2b80a6334e9a2914f0cea6))

- **api**: Activation warns when a constant link changes
  ([`9857dc9`](https://github.com/cBioPortal/cell-explorer-py/commit/9857dc9d6a5479265f1487badc6e79586726ed58))

- **api**: Keep counts when an IDs column is missing; read IDs before writing
  ([`0e842b7`](https://github.com/cBioPortal/cell-explorer-py/commit/0e842b7e14e38fc3fba20734028eaef0e0756609))

- **api**: Keep the retired binding and default view columns one release
  ([`3a97571`](https://github.com/cBioPortal/cell-explorer-py/commit/3a975711b26b4f9c242d6b4144fc7f9f107ec643))

- **api**: Switching Reads from reads the IDs column for the new column
  ([`8f6e63c`](https://github.com/cBioPortal/cell-explorer-py/commit/8f6e63c4d5d5fc7ad68d1024b597018db62d278a))

- **api**: Undo and restore leave a constant's mapping to Field mapping
  ([`40f5b31`](https://github.com/cBioPortal/cell-explorer-py/commit/40f5b3176292b86978331a5367a985ae09bf2cb3))

### Chores

- **api**: Drop an unused import; delete store links via db.exec
  ([`74a181e`](https://github.com/cBioPortal/cell-explorer-py/commit/74a181e761c7a0866d72d7d0848fc5c6cd77d5ce))

### Features

- **api**: A constant on a field with terms picks a term and confirms its mapping
  ([`390d0e9`](https://github.com/cBioPortal/cell-explorer-py/commit/390d0e92a10a2ead2028c9e19ab3597920ed1e84))

- **api**: A new store starts with a copy of the live store's links and default view
  ([`eda8215`](https://github.com/cBioPortal/cell-explorer-py/commit/eda82153180bf99c6161b7fac0a5707f48e2c98a))

- **api**: Activation checks compare the draft's links and default view with the live store's
  ([`694cc31`](https://github.com/cBioPortal/cell-explorer-py/commit/694cc31a198c260175d386657c3699402b8a25e9))

- **api**: Admin field, value-map and default-view endpoints take a store
  ([`29a1763`](https://github.com/cBioPortal/cell-explorer-py/commit/29a1763551db2d2e53286e557886d89ad398e16e))

- **api**: Field bindings and the default view belong to a store
  ([`f1022a5`](https://github.com/cBioPortal/cell-explorer-py/commit/f1022a5c57ae7a3c2233bdcf6d09523a9851318b))

- **api**: Formal store-switch warnings; fields with no column assigned
  ([`6e184df`](https://github.com/cBioPortal/cell-explorer-py/commit/6e184df02e588948b44baa2f407e017a36201bf6))

- **api**: Optional IDs-from column on a field mapping
  ([`a6cddcd`](https://github.com/cBioPortal/cell-explorer-py/commit/a6cddcdbb0f0f42a55c45f3792b1716fc53326cd))

- **api**: Show a constant's term and which fields pick terms
  ([`2250ef1`](https://github.com/cBioPortal/cell-explorer-py/commit/2250ef18f265df7e3013d0926f35f1b24f9bef6a))

- **api**: Store responses carry version and last-live time
  ([`acff06e`](https://github.com/cBioPortal/cell-explorer-py/commit/acff06e403069f009241955c7dd2e3f89df8d008))

- **api**: Stores get a per-dataset version and remember when they were last live
  ([`56ebc4c`](https://github.com/cBioPortal/cell-explorer-py/commit/56ebc4c18fdeb4f6f0b318fc26c8a9f5239b3fcd))

- **api**: Suggest uses IDs from the admin-set column
  ([`ac7b518`](https://github.com/cBioPortal/cell-explorer-py/commit/ac7b518e6aa501c4cdec0c5636975f9e5c2c066e))

- **api**: Term helpers for constants that pick a term
  ([`4301c76`](https://github.com/cBioPortal/cell-explorer-py/commit/4301c7651c6f378d620ba4b7633bc373ce48125c))

### Refactoring

- **api**: Stop looking for ontology-ID columns
  ([`9eb7649`](https://github.com/cBioPortal/cell-explorer-py/commit/9eb764931a4b4d0217fcd5d62ef6eea6ad5edf0c))

### Testing

- **api**: A failed mapping write takes the constant change back
  ([`808a7c3`](https://github.com/cBioPortal/cell-explorer-py/commit/808a7c322223435fee35cfa624b7287b814be313))


## v0.17.0 (2026-12-16)

### Bug Fixes

- **api**: A concurrent store activation is a 409, not a 500
  ([`58aa173`](https://github.com/cBioPortal/cell-explorer-py/commit/58aa17374f1c64fa226b413829c5cfad328bb48e))

- **api**: A failed latest harvest blocks activation even on a first attempt
  ([`e8a3987`](https://github.com/cBioPortal/cell-explorer-py/commit/e8a398734ba101ae9928f3d88cf1a784e0d51771))

- **api**: A garbled log line no longer ends history; split-line test
  ([`184961d`](https://github.com/cBioPortal/cell-explorer-py/commit/184961da53dd5822ca5573779968bad0cb4261b0))

- **api**: Alembic check ignores the retired dataset_metadata table
  ([`2bebb23`](https://github.com/cBioPortal/cell-explorer-py/commit/2bebb23e084aadd852b792d5066bdef528ed6f63))

- **api**: Audit the legacy MCP revoke endpoint
  ([`8cc68bb`](https://github.com/cBioPortal/cell-explorer-py/commit/8cc68bb9a28f128a8a2bc21f53063e12d053a1e1))

- **api**: Backfill only roles present in data
  ([`aa2d933`](https://github.com/cBioPortal/cell-explorer-py/commit/aa2d933002b9c8d0ca425d70b0feab8bbf00179a))

- **api**: Bound the dense X descriptor sample
  ([`7c8ab15`](https://github.com/cBioPortal/cell-explorer-py/commit/7c8ab15f7f20e034f3d18a8f5f1dc7280ec2144f))

- **api**: Bypass the user cache entirely when its TTL is 0
  ([`1ec5d92`](https://github.com/cBioPortal/cell-explorer-py/commit/1ec5d92347274608143e81f358fb4177b22e4e85))

- **api**: Chain dataset stores migrations after users and roles
  ([`60f09ef`](https://github.com/cBioPortal/cell-explorer-py/commit/60f09eff1acc37a1decee71db468ba6a2c1fb5f7))

- **api**: Commit a new store before harvesting it
  ([`cbc1cc5`](https://github.com/cBioPortal/cell-explorer-py/commit/cbc1cc52ff691e10e90ee92eec09fc69de8fb92d))

- **api**: Configure structlog in the chat CLI so warnings stay on stderr
  ([`dc9003f`](https://github.com/cBioPortal/cell-explorer-py/commit/dc9003fb972ad6348b522a146b917605e88b8f97))

- **api**: Drop a bad cached download; keep the build date on identical rebuilds; warn on a missing
  licence
  ([`343ef76`](https://github.com/cBioPortal/cell-explorer-py/commit/343ef76c7d3e43833536053359853a251f42af6b))

- **api**: Explicit column on an old harvest resolves as missing
  ([`b424917`](https://github.com/cBioPortal/cell-explorer-py/commit/b4249179e4f45affb2bff241945c1a87af2d0348))

- **api**: Field edits check only the names they change
  ([`f55d2ae`](https://github.com/cBioPortal/cell-explorer-py/commit/f55d2aeb82333c1fddd64d6d0a8c18c1f2a0c999))

- **api**: Final review fixes for backend logging
  ([`2ea7659`](https://github.com/cBioPortal/cell-explorer-py/commit/2ea7659007e85f87329f928f1d8c903150826b4a))

- **api**: Gene symbols need a symbol column, symbol ids or an explicit choice
  ([`81a5be4`](https://github.com/cBioPortal/cell-explorer-py/commit/81a5be4535c3c36e4631f6abbc5c7390e4a6c661))

- **api**: Give seeded datasets an active store
  ([`862f96c`](https://github.com/cBioPortal/cell-explorer-py/commit/862f96c41e215de56f68e67e83297bc49125b154))

- **api**: Keep dataset_metadata through the rolling deploy (expand, then contract)
  ([`8a49ae3`](https://github.com/cBioPortal/cell-explorer-py/commit/8a49ae36ab0b34b63a283242afd990146c697c55))

- **api**: Keep retired filter and facet_columns columns one release
  ([`88c68dd`](https://github.com/cBioPortal/cell-explorer-py/commit/88c68dda608479eaa365d739879e9ebc8957e4d4))

- **api**: Keep same-stamp pod log lines and never block follow on its own queue
  ([`b338294`](https://github.com/cBioPortal/cell-explorer-py/commit/b338294d39aed6faf3c6ab189516e2d6826b2f30))

- **api**: Keep term search off the event loop and precompute normalised text
  ([`5c9f263`](https://github.com/cBioPortal/cell-explorer-py/commit/5c9f263e3c1f1157ac0fb810d894836f01296913))

- **api**: Log reasons on auth routes, MCP caller ids, and omit empty context keys
  ([`fe59c17`](https://github.com/cBioPortal/cell-explorer-py/commit/fe59c17c1cf51e230b6f956dd213d3ee504e86cc))

- **api**: Log the store path in chat open failures and harvest results
  ([`c246da4`](https://github.com/cBioPortal/cell-explorer-py/commit/c246da4f100fe97da0a9ab9d57605429d065eaa3))

- **api**: Make ensure_terms concurrency-safe and keep the ontology parse off the loop
  ([`2091089`](https://github.com/cBioPortal/cell-explorer-py/commit/20910892bd5133db0532a24733788e88f3b40dd7))

- **api**: Make request log middleware outermost so unhandled 500s get an ID
  ([`81e845b`](https://github.com/cBioPortal/cell-explorer-py/commit/81e845b933c1872091010c803ddb1eebdf7c999f))

- **api**: Make startup line best-effort, mark refresh-failure user as unverified, test limit flag
  ([`051de69`](https://github.com/cBioPortal/cell-explorer-py/commit/051de69c496935695cdc5e5d48f056eae5187b08))

- **api**: One value map batch per request; confirm skips targets no longer allowed
  ([`4a0235e`](https://github.com/cBioPortal/cell-explorer-py/commit/4a0235e8ebe087409076d7086372851bc9110b1f))

- **api**: Preflight warns about filters, obs columns and obsm keys visitors would lose
  ([`f6edee3`](https://github.com/cBioPortal/cell-explorer-py/commit/f6edee3f258af102716e6f02d29cf7c84566ee7b))

- **api**: Quiet httpx2/httpcore2 request logs like httpx
  ([`e1539aa`](https://github.com/cBioPortal/cell-explorer-py/commit/e1539aa3f116672ac9291dcf9769edbab4fcd787))

- **api**: Re-harvest a reused store when the dataset path switches to it
  ([`6d22209`](https://github.com/cBioPortal/cell-explorer-py/commit/6d2220959f5cb1d8c81c95da5c42b080954e72fe))

- **api**: Read var columns via var_column for descriptor detection
  ([`9bb9b44`](https://github.com/cBioPortal/cell-explorer-py/commit/9bb9b44f427a7f584feac5fc820344a6b8a18132))

- **api**: Record every obsm array's size and tell unknown sizes from no embedding
  ([`e4df804`](https://github.com/cBioPortal/cell-explorer-py/commit/e4df804d20629d0858e2c38a6c913c19fd027b7b))

- **api**: Reference build uses GENCODE primary-assembly files, retries flaky downloads, pins the
  developmental-stage licence
  ([`26edb84`](https://github.com/cBioPortal/cell-explorer-py/commit/26edb844876fbf58302718a7a4ee50e80d2aebc6))

- **api**: Refresh roles after commit; cheaper grantable_roles
  ([`a1b35b2`](https://github.com/cBioPortal/cell-explorer-py/commit/a1b35b22974b3a95132dd2a53c836db52222f2bb))

- **api**: Release log stream slot even if the response never starts
  ([`b668afa`](https://github.com/cBioPortal/cell-explorer-py/commit/b668afa75d6ff04278f409c0b6954dd37dc04a7a))

- **api**: Require value in descriptor override body
  ([`100ad8c`](https://github.com/cBioPortal/cell-explorer-py/commit/100ad8c56efe80049795f2967c6b484cf8fa0277))

- **api**: Reset integer id sequences after the Postgres copy; tighten term tests
  ([`5f204a2`](https://github.com/cBioPortal/cell-explorer-py/commit/5f204a2d801041587e3a161be1c30abf76e96344))

- **api**: Resolve users in token exchange
  ([`09f12b0`](https://github.com/cBioPortal/cell-explorer-py/commit/09f12b003fb874b5959981a8417d2430ee49609e))

- **api**: Resolved bindings name the bound column when it cannot be used
  ([`c643e14`](https://github.com/cBioPortal/cell-explorer-py/commit/c643e14f692b2ef2a31436ef351718c58bc02f61))

- **api**: Sample housekeeping genes first for dense X
  ([`4ce3788`](https://github.com/cBioPortal/cell-explorer-py/commit/4ce3788f5bc50611585ba3189a95527b91ac22b3))

- **api**: Show disabled users an error on MCP consent instead of looping
  ([`19e8a67`](https://github.com/cBioPortal/cell-explorer-py/commit/19e8a670b24cc5813a94173c29db9cadae755f62))

- **api**: Store preview keeps hidden datasets 404 for MCP callers and notes its denial
  ([`b8eb38f`](https://github.com/cBioPortal/cell-explorer-py/commit/b8eb38fc4257b09d98df18b16af5a88262faa79e))

- **api**: Type field kind as schema|custom; document clearing a description
  ([`177876a`](https://github.com/cBioPortal/cell-explorer-py/commit/177876aeca2b9af11b73adcc483065bdaec6f8fe))

- **value-map**: Cap harvest count reads, keep code dtype, count off the event loop
  ([`1bbdf95`](https://github.com/cBioPortal/cell-explorer-py/commit/1bbdf95f76572dd530d7976121d9b930ff1c6065))

- **value-map**: Collections and admin dataset list defer value facts
  ([`b312910`](https://github.com/cBioPortal/cell-explorer-py/commit/b312910f86cdb4c78f7b30eda16d912d2d6dbada))

- **value-map**: Confirm all skips orphaned suggestions
  ([`bac9233`](https://github.com/cBioPortal/cell-explorer-py/commit/bac92337d01c45e3168f79df6b8f0739246e6e3d))

- **value-map**: Keep caller objects valid and source on confirm
  ([`da1913f`](https://github.com/cBioPortal/cell-explorer-py/commit/da1913f9b43a42d94b46f1a8d195f01e8c8a8341))

- **value-map**: Load each ontology once per batch; pre-checks only check allowed terms
  ([`71bca5c`](https://github.com/cBioPortal/cell-explorer-py/commit/71bca5c0b2e0828a9b89f1d2d32765cdc36e8ce2))

- **value-map**: Organism targets validate without an ontology file; suggest per field
  ([`8f3bf83`](https://github.com/cBioPortal/cell-explorer-py/commit/8f3bf836efb9393c22b26eadd4bd719b16d48291))

- **value-map**: Pair is_primary labels with is_primary_data for file id suggestions
  ([`37b29e1`](https://github.com/cBioPortal/cell-explorer-py/commit/37b29e11b9f3c64f2e164f2c7c2a793acef8c9ac))

- **value-map**: Release mismatch is 409 and unknown term 422, not 500
  ([`1444f9a`](https://github.com/cBioPortal/cell-explorer-py/commit/1444f9a14fdd34fb189556d03e719a069b20e250))

- **value-map**: Suggest from the active store only; suggest when a store is activated
  ([`7fd09ac`](https://github.com/cBioPortal/cell-explorer-py/commit/7fd09acc2df189c9ce799fc68aa4ca99608506f0))

### Chores

- **api**: Reference files built from publisher releases
  ([`8ce77c7`](https://github.com/cBioPortal/cell-explorer-py/commit/8ce77c776ef714b86e1b9ce941f5ed5465f62b89))

### Documentation

- **api**: MCP calls use live roles, not the grant snapshot
  ([`b8ed792`](https://github.com/cBioPortal/cell-explorer-py/commit/b8ed79217fe02a6fca7ac53eb64bc4f52cb07538))

- **api**: Note that role registration commits the caller's session
  ([`a4e5b75`](https://github.com/cBioPortal/cell-explorer-py/commit/a4e5b75f98e6ef6a81f7a83ec7568450811ffc0d))

- **value-map**: Suggest_on_activation logs suggestion failures
  ([`1a987da`](https://github.com/cBioPortal/cell-explorer-py/commit/1a987da4d9c6654f7b40a80c90e628101d3e1068))

### Features

- Chat and MCP read the recorded gene column and value type
  ([`105f222`](https://github.com/cBioPortal/cell-explorer-py/commit/105f222c0ed14103281b988771958e18088934f2))

- Suggest after harvest; ontology on fields
  ([`21a305d`](https://github.com/cBioPortal/cell-explorer-py/commit/21a305d64532c1eee3d5901e5db0ea4dc6317dae))

- **admin**: Delete a datasource
  ([`7032485`](https://github.com/cBioPortal/cell-explorer-py/commit/7032485ba8ecada5758300e65c0ff91728ddb3a2))

- **admin**: Describe datasource types in the API
  ([`6a3d49f`](https://github.com/cBioPortal/cell-explorer-py/commit/6a3d49f4a83add69c32181c85217676f7e350dec))

- **api**: Add roles table and users.kind
  ([`069f4c8`](https://github.com/cBioPortal/cell-explorer-py/commit/069f4c8bb55831a097186d55a6ca9bc73a6be941))

- **api**: Admin endpoints to add, activate and delete dataset stores
  ([`9cc3318`](https://github.com/cBioPortal/cell-explorer-py/commit/9cc331833c0af8e14f6bfaeacb2a0f9c89624d83))

- **api**: Admin fields API; filters reference fields
  ([`4c577ab`](https://github.com/cBioPortal/cell-explorer-py/commit/4c577abd67e24c8503538a25a5a7c3cbbd8254c8))

- **api**: Admin logs endpoints
  ([`20b568b`](https://github.com/cBioPortal/cell-explorer-py/commit/20b568ba751eca95669511eea542acfeb64aee0a))

- **api**: Admin preview of an inactive store
  ([`7a5cdcf`](https://github.com/cBioPortal/cell-explorer-py/commit/7a5cdcf3b13eede66501442c66597e2864f2371f))

- **api**: Admin term search across datasets
  ([`8ee0027`](https://github.com/cBioPortal/cell-explorer-py/commit/8ee0027dd3c15226f8982cc2d83f9ee4891182fb))

- **api**: Admin term search and reference listing
  ([`6e78434`](https://github.com/cBioPortal/cell-explorer-py/commit/6e784344c10522aae707c03a9846e9ef5b8dcdd5))

- **api**: Admin value map routes
  ([`a84b649`](https://github.com/cBioPortal/cell-explorer-py/commit/a84b6491ddc4ce3ab21e24218328ec4ab51778ac))

- **api**: Admins grant roles, disable users and revoke MCP access
  ([`2106e69`](https://github.com/cBioPortal/cell-explorer-py/commit/2106e69e970b88bdca303e94d780c1af4bb89104))

- **api**: Apply app-granted roles on every auth path
  ([`aa53cb5`](https://github.com/cBioPortal/cell-explorer-py/commit/aa53cb5e126e619126064b5aac237fee87221c77))

- **api**: Catalog, chat and preflight resolve filters through bindings
  ([`8e93d3a`](https://github.com/cBioPortal/cell-explorer-py/commit/8e93d3a29ebef1f73abdead956442a168a1c3985))

- **api**: Conformance level per dataset store
  ([`acfb61d`](https://github.com/cBioPortal/cell-explorer-py/commit/acfb61d923c9838ecbe0925eb7351d1ec22e9a8b))

- **api**: Coverage rows list what blocks the next level
  ([`d5ff0dd`](https://github.com/cBioPortal/cell-explorer-py/commit/d5ff0dd239dd202c9cd1d974604c2c55fd73524c))

- **api**: Dataset field bindings replace facet_columns
  ([`4c2d7d4`](https://github.com/cBioPortal/cell-explorer-py/commit/4c2d7d430fa3e553662f35b876410615a7cb23f8))

- **api**: Dataset stores table with one active store per dataset
  ([`1d32fbf`](https://github.com/cBioPortal/cell-explorer-py/commit/1d32fbf76cb6e6f17b653c7b0a2b7334e5167bd6))

- **api**: Descriptor overrides per store and effective descriptors in responses
  ([`d405d0d`](https://github.com/cBioPortal/cell-explorer-py/commit/d405d0d60e99c6d081073d756b4870bf1efedcdd))

- **api**: Detect dataset descriptors from a store
  ([`bd780b7`](https://github.com/cBioPortal/cell-explorer-py/commit/bd780b76e8c2ec54757289d8c3a0495732dd7569))

- **api**: Drop datasets.facet_columns
  ([`5477e44`](https://github.com/cBioPortal/cell-explorer-py/commit/5477e4434988b2ad3adcea183fd8615374f1391d))

- **api**: Fields table; filters point at fields
  ([`4761548`](https://github.com/cBioPortal/cell-explorer-py/commit/4761548c043ef417289b232c965ad614e97c5705))

- **api**: Format logs with structlog, same JSON lines
  ([`3c29451`](https://github.com/cBioPortal/cell-explorer-py/commit/3c29451ae92ec0c763e6b09d9ee636e8e8774e84))

- **api**: Harvested metadata belongs to a store
  ([`ff55c35`](https://github.com/cBioPortal/cell-explorer-py/commit/ff55c3589ab61bd1e9929908cc8daa093ba3a1bd))

- **api**: JSON log lines with request context, written off the request path
  ([`16a5513`](https://github.com/cBioPortal/cell-explorer-py/commit/16a55133ec4b63ba13e3924d4a7ca4aed8935b40))

- **api**: Load ontology terms and their ancestors on demand
  ([`3f0851a`](https://github.com/cBioPortal/cell-explorer-py/commit/3f0851ad21e5fe465a49075b1ced38203997482a))

- **api**: Log chat turns, dataset open and harvest results, startup summary
  ([`5ef9a97`](https://github.com/cBioPortal/cell-explorer-py/commit/5ef9a97e3def156847bf52cf699b6cb3dfac871e))

- **api**: Log sources for file and Kubernetes pod logs
  ([`9de77af`](https://github.com/cBioPortal/cell-explorer-py/commit/9de77af34e4e903fa8f8deee1c849a1237a58c5e))

- **api**: Make reference builds the reference files from publisher releases
  ([`2269198`](https://github.com/cBioPortal/cell-explorer-py/commit/22691981a34acc301412af106ccdf1fa7a68485c))

- **api**: Map schema fields to their ontology, allowed terms and placeholders
  ([`04c0517`](https://github.com/cBioPortal/cell-explorer-py/commit/04c05175cdc61c52dfbd0eae4900153896b39f4d))

- **api**: Mapping coverage across datasets
  ([`94e633f`](https://github.com/cBioPortal/cell-explorer-py/commit/94e633f3ac2a467fba164e6becb612e8d30654bf))

- **api**: Per-field binding endpoint and admin bindings
  ([`956f226`](https://github.com/cBioPortal/cell-explorer-py/commit/956f226a77b361b7bd260a30b4ab0b633f652513))

- **api**: Primary or derived datasets with lineage
  ([`fae47dc`](https://github.com/cBioPortal/cell-explorer-py/commit/fae47dc1c127cec92e154f00092a09e7f4c245fc))

- **api**: Readable console logs in development (LOG_CONSOLE_FORMAT=text)
  ([`33713b1`](https://github.com/cBioPortal/cell-explorer-py/commit/33713b159f35124b3252e6b44ffe64427e0f4f41))

- **api**: Record descriptors per store at harvest
  ([`fa92f9a`](https://github.com/cBioPortal/cell-explorer-py/commit/fa92f9a0a0145bf41dfbc529981b8bcf5f20dd25))

- **api**: Record in-app origin and provider last-seen for roles
  ([`f5f9e44`](https://github.com/cBioPortal/cell-explorer-py/commit/f5f9e443ed5aad77af97f3f08e0752fc2765e801))

- **api**: Record the requested dataset on a 404
  ([`32f2ff6`](https://github.com/cBioPortal/cell-explorer-py/commit/32f2ff6660f7f5f2d2d604048bcbf7c01cd268b5))

- **api**: Record the share of gene ids found in the pinned GENCODE release
  ([`bfccbdc`](https://github.com/cBioPortal/cell-explorer-py/commit/bfccbdc672fd34e24df2cf737dcd4bcb7fbae61c))

- **api**: Reference pins with provenance; converter for publisher releases
  ([`534ee12`](https://github.com/cBioPortal/cell-explorer-py/commit/534ee12333822cd8c9b67ab7b3dd3e45e28b8eb7))

- **api**: Reference release, term and ancestor tables
  ([`19fb568`](https://github.com/cBioPortal/cell-explorer-py/commit/19fb5685ef024d81aa06d301365584dc7674e5a7))

- **api**: Reference sources with provenance and mapping counts
  ([`d7b3b5a`](https://github.com/cBioPortal/cell-explorer-py/commit/d7b3b5a2ea064443aa196fc02baf9a2fa0135f10))

- **api**: Request IDs and one access record per request
  ([`98126f2`](https://github.com/cBioPortal/cell-explorer-py/commit/98126f299df5612c26207dc3559213daa912d5b8))

- **api**: Resolve users with app-granted roles
  ([`6f73791`](https://github.com/cBioPortal/cell-explorer-py/commit/6f73791fd9bfc905015db864c7b70beffd2b5e86))

- **api**: Roles admin endpoints and user kind
  ([`7951d51`](https://github.com/cBioPortal/cell-explorer-py/commit/7951d5135dff89ac93897a757dc8a6f45eb2942d))

- **api**: Roles service with automatic registration
  ([`65025dc`](https://github.com/cBioPortal/cell-explorer-py/commit/65025dc6efa97476cb500f1381c3a0eb3cd20c83))

- **api**: Show provider roles in user list, issuer in user detail, admin reason source
  ([`d64888e`](https://github.com/cBioPortal/cell-explorer-py/commit/d64888e6b1b7fbbc71bdba94e3875e606cb01d8e))

- **api**: Stamp user, dataset and refusal reason on request logs
  ([`e207b79`](https://github.com/cBioPortal/cell-explorer-py/commit/e207b7967229d3acaa82a7d25c0aad93d34edc35))

- **api**: Stop log paging at pre-JSON lines; report how far a page searched
  ([`5f55504`](https://github.com/cBioPortal/cell-explorer-py/commit/5f5550444549b80b2c944d0cf0dcce0b53e35d2d))

- **api**: Users list, detail, audit and access report for admins
  ([`86bf95d`](https://github.com/cBioPortal/cell-explorer-py/commit/86bf95de036d6b6cf02dd7d9747ebc720eb9ebae))

- **api**: Users, user roles and user audit tables
  ([`88507b1`](https://github.com/cBioPortal/cell-explorer-py/commit/88507b10914ecfed39c3f81b243df412f51e51f6))

- **api**: Value-map drift in the store activation preflight
  ([`262d32c`](https://github.com/cBioPortal/cell-explorer-py/commit/262d32c2f0ba3c7fefa2978b371a8aad8ef87894))

- **api**: Vendor pinned ontology, OncoTree and GENCODE reference files
  ([`7335415`](https://github.com/cBioPortal/cell-explorer-py/commit/73354157bc27db02b02e3fce926413545558136d))

- **api**: Whole-ontology lookup and term detail for admins
  ([`80871c0`](https://github.com/cBioPortal/cell-explorer-py/commit/80871c0ba2ae0f86ed4b5f82284d73620f7732ad))

- **db**: Value map tables and one-active-release guard
  ([`c56dc93`](https://github.com/cBioPortal/cell-explorer-py/commit/c56dc93e36c6d753295878b752dd26741ec0a723))

- **harvest**: Record values, counts and id pairs for mapping
  ([`6151d05`](https://github.com/cBioPortal/cell-explorer-py/commit/6151d0530e19b49208c866c868ab37470c292724))

- **reference**: Tolerant term matching for suggestions and search
  ([`23d1707`](https://github.com/cBioPortal/cell-explorer-py/commit/23d1707afd9cd1c3a6ec2814359924157c52dfb1))

- **value-map**: Suggestion engine
  ([`771dc0c`](https://github.com/cBioPortal/cell-explorer-py/commit/771dc0c8876bb2a42e309eacdc1a1b5407b4a7cd))

- **value-map**: Undo and restore from history
  ([`0549663`](https://github.com/cBioPortal/cell-explorer-py/commit/0549663212da4aa7949d6e11ae90e639ca04ce20))

- **value-map**: Validated writes with history
  ([`b51f580`](https://github.com/cBioPortal/cell-explorer-py/commit/b51f580650d25d986b89313a1aff3621da5aebe2))

### Performance Improvements

- **api**: Assess conformance for many stores in a fixed number of queries
  ([`223f277`](https://github.com/cBioPortal/cell-explorer-py/commit/223f277bc065b2fae2953ea456088fd7d6944033))

- **api**: Load lineage once for the admin dataset list
  ([`d0744f4`](https://github.com/cBioPortal/cell-explorer-py/commit/d0744f4068d711757b6f1e18e543a7d9095de9e0))

### Refactoring

- **api**: Event log lines use structlog loggers
  ([`efb195c`](https://github.com/cBioPortal/cell-explorer-py/commit/efb195c5917695ad3dcc57407c3b04ced33c69a6))

- **api**: Guard the admin users router as a whole
  ([`e49793c`](https://github.com/cBioPortal/cell-explorer-py/commit/e49793c2356c5826cb900ab01bc46acdf54c136b))

- **api**: Log events with names and fields instead of sentences
  ([`98813c1`](https://github.com/cBioPortal/cell-explorer-py/commit/98813c1f2d43d9cef2bab6f2584859f63d9bc35a))

- **api**: Read dataset location from its active store
  ([`9522fe5`](https://github.com/cBioPortal/cell-explorer-py/commit/9522fe553238c8b727da9dd611f09f97c0ebc6e9))

- **api**: Structured field/reason for brand field warnings
  ([`0ef4fdf`](https://github.com/cBioPortal/cell-explorer-py/commit/0ef4fdf85b6b22898149d3aaf4798b18ada40dec))

### Testing

- **api**: Bindings migration keeps edited filter fields
  ([`c50d3bf`](https://github.com/cBioPortal/cell-explorer-py/commit/c50d3bf24e59003f318d942e723140d6394db998))

- **api**: Build test datasets through a factory with an active store
  ([`0ec2103`](https://github.com/cBioPortal/cell-explorer-py/commit/0ec2103f4293f37dff1e25b4e77b410b8372ce8b))

- **api**: Copy a lineage row in the SQLite to Postgres copy test
  ([`541e82d`](https://github.com/cBioPortal/cell-explorer-py/commit/541e82d7de378c97a5fe95dc84ba75c68343941d))

- **api**: Drain the log queue before reading the access record
  ([`f9b648e`](https://github.com/cBioPortal/cell-explorer-py/commit/f9b648e1820ea7676e614da3f905fb7936b2e9cf))

- **api**: Include users tables in the postgres copy test
  ([`7372136`](https://github.com/cBioPortal/cell-explorer-py/commit/7372136f34aaa6e4198e3e8b3725ef989de4f71a))

- **api**: Users and request-log tests build datasets with an active store
  ([`a3a9f6d`](https://github.com/cBioPortal/cell-explorer-py/commit/a3a9f6da2ba6f629755ac2ae190ece5ad56ff810))

- **value-map**: Value map service on Postgres
  ([`69c033b`](https://github.com/cBioPortal/cell-explorer-py/commit/69c033b8b809ec14bc730dd12090d17ea11a58b6))


## v0.16.1 (2026-12-11)

### Bug Fixes

- **api**: Never cache a missing frontend asset; keep hashed ones for good
  ([`482d517`](https://github.com/cBioPortal/cell-explorer-py/commit/482d517ba834ce3e0aef3112ac73564f94dcb929))


## v0.16.0 (2026-12-11)

### Bug Fixes

- **api**: Allow clearing facet_columns without column facts
  ([`79d19a1`](https://github.com/cBioPortal/cell-explorer-py/commit/79d19a1e4aed6ed8984cf5a693edc7f5da92cd1e))

- **api**: Auto skips columns held by turned-off filters
  ([`f240a02`](https://github.com/cBioPortal/cell-explorer-py/commit/f240a02ae11a42762cc3a074bc7777b6b230fa54))

- **api**: Filter create race and self-duplicate check
  ([`2dbbc7f`](https://github.com/cBioPortal/cell-explorer-py/commit/2dbbc7f3fe9653fdfbbfd096b2241922ad68e6ea))

- **api**: Harden consent origin check, redirect host display and csrf compare
  ([`4951cfa`](https://github.com/cBioPortal/cell-explorer-py/commit/4951cfa187a0abb3b973d4e6ecf3ef864c67a87b))

- **api**: Harden the MCP sign-in OAuth server
  ([`1a49f83`](https://github.com/cBioPortal/cell-explorer-py/commit/1a49f83ae7e67aee3a280ea649b85597ba0cd494))

- **api**: Keep requested scopes on MCP connections
  ([`36f77b0`](https://github.com/cBioPortal/cell-explorer-py/commit/36f77b0729b7eaa2808ed90d1d968ff94cfbbb42))

- **api**: Let copy_to_postgres replace migration-seeded filters
  ([`f9d3b38`](https://github.com/cBioPortal/cell-explorer-py/commit/f9d3b3897e77289ffd41b5d4ec9d250eed894cb8))

- **api**: Name the store in strata summary failure log
  ([`201928d`](https://github.com/cBioPortal/cell-explorer-py/commit/201928d9a993372c462fb55a803434f394a918d9))

### Chores

- **api**: Seed default filters in db-seed
  ([`7ba22b3`](https://github.com/cBioPortal/cell-explorer-py/commit/7ba22b3c780ab0c5e4cc73837f351891cc992c71))

### Code Style

- **api**: Wrap facet validation docstring
  ([`865a53a`](https://github.com/cBioPortal/cell-explorer-py/commit/865a53a120083b75a5808623dd69c946895ce04b))

### Documentation

- **api**: Describe per-dataset facet tag
  ([`cdaf647`](https://github.com/cBioPortal/cell-explorer-py/commit/cdaf647be21c6fcc52e91cf21b94601eb7d8f7cd))

### Features

- **api**: Accept MCP API tokens on collection routes
  ([`9fbbe8e`](https://github.com/cBioPortal/cell-explorer-py/commit/9fbbe8e7b440c01cb404ade7f9cce6edae9939c7))

- **api**: Accept MCP API tokens on dataset routes
  ([`410c617`](https://github.com/cBioPortal/cell-explorer-py/commit/410c6171055de1c7222a2ae840be30d67e7317f2))

- **api**: Admin endpoints for MCP resources and connections
  ([`618e11f`](https://github.com/cBioPortal/cell-explorer-py/commit/618e11f8664450842671c318f12061f49859f5b5))

- **api**: Admin settings for priority filters
  ([`493cf4c`](https://github.com/cBioPortal/cell-explorer-py/commit/493cf4c3ccfd95b06b0cb5b72c6f1c7fdf6ac846))

- **api**: Admins can read every dataset
  ([`6b747f4`](https://github.com/cBioPortal/cell-explorer-py/commit/6b747f4838670cb3a5301a7794d106233fc6a14e))

- **api**: Four main filters with per-dataset facet resolver
  ([`8623be4`](https://github.com/cBioPortal/cell-explorer-py/commit/8623be4e6e205ba9d774577db59e6273be5b9f22))

- **api**: Hashed OAuth token and MCP key store
  ([`f499e16`](https://github.com/cBioPortal/cell-explorer-py/commit/f499e1634aa60c0775ddbd4b0c2807ffe2243047))

- **api**: List facet definitions for admins
  ([`bc69779`](https://github.com/cBioPortal/cell-explorer-py/commit/bc69779106b66e75f507306b4cd9591ca10f74a2))

- **api**: Load filter definitions per request
  ([`32d2215`](https://github.com/cBioPortal/cell-explorer-py/commit/32d221579beb7204f9344dff6e7ce52390f346e7))

- **api**: Mount MCP sign-in routes and consent page under /api/oauth
  ([`070b1d6`](https://github.com/cBioPortal/cell-explorer-py/commit/070b1d64933901ca988968f4986d3a8a42552525))

- **api**: OAuth provider for MCP sign-in backed by Postgres
  ([`76c8f30`](https://github.com/cBioPortal/cell-explorer-py/commit/76c8f303877d09f4cd2f30163d54c37f51a6b762))

- **api**: OAuth tables and PUBLIC_URL setting for MCP sign-in
  ([`dbcb0d5`](https://github.com/cBioPortal/cell-explorer-py/commit/dbcb0d5c5c04f9eb8116f4d690e5971fb75c7a2b))

- **api**: Per-dataset MCP flag for private datasets
  ([`490f2d1`](https://github.com/cBioPortal/cell-explorer-py/commit/490f2d1f248b24fe7e66b4779a91463d26b8aafc))

- **api**: Record strata summary in dataset metadata harvest
  ([`6212320`](https://github.com/cBioPortal/cell-explorer-py/commit/62123205eecfe2ef005026f980673141af639cf1))

- **api**: Rotate an MCP server's key by re-registering its URL
  ([`a17e24a`](https://github.com/cBioPortal/cell-explorer-py/commit/a17e24a591493c90e403e66c5c3d1c966c288c95))

- **api**: Set facet_columns through the admin dataset update
  ([`96a43ae`](https://github.com/cBioPortal/cell-explorer-py/commit/96a43ae2e1a59100f2553d04b2ac5f54dfdd1520))

- **api**: Store per-dataset facet_columns
  ([`524dd3b`](https://github.com/cBioPortal/cell-explorer-py/commit/524dd3bd35ebd5685d69b94a9eda9c6fcd4a9c50))

- **api**: Store priority filters in the database
  ([`55e4aef`](https://github.com/cBioPortal/cell-explorer-py/commit/55e4aefc8a220364e4abf9c6f1fbce88f0e06e1a))

- **api**: Tag columns with the per-dataset facet resolver
  ([`8c87e8c`](https://github.com/cBioPortal/cell-explorer-py/commit/8c87e8c43105128d63f1b4498d73da5797bd92db))

- **api**: Token exchange for MCP servers
  ([`ca2b3e2`](https://github.com/cBioPortal/cell-explorer-py/commit/ca2b3e2f2a6008b879617eaa3db26d19a4ee281c))

### Testing

- **api**: Drop unused app fixture
  ([`b57b308`](https://github.com/cBioPortal/cell-explorer-py/commit/b57b308a9e008e109378642715fdd0625bc1c50b))

- **api**: Expect the OAuth tables in the SQLite-to-Postgres copy
  ([`61e71d9`](https://github.com/cBioPortal/cell-explorer-py/commit/61e71d97f2a86f98fff46bfedd6a72cc9799ad3a))

- **api**: Prove admin revoke hides datasets from issued MCP tokens
  ([`0669a15`](https://github.com/cBioPortal/cell-explorer-py/commit/0669a1528083015dbfa931a4810d0ea8d9b3822b))

- **api**: Turned-off filter columns in the dataset PUT response and clash
  ([`43abd0d`](https://github.com/cBioPortal/cell-explorer-py/commit/43abd0d00143a73a0cba5ff8d50a6dadb150e06f))


## v0.15.0 (2026-11-10)

### Bug Fixes

- **api**: Make signed-out chat limits atomic and cap the size of signed-out turns
  ([`5e6fb1a`](https://github.com/cBioPortal/cell-explorer-py/commit/5e6fb1a5d78141d75799d7e2baa3952b2f11997a))

### Features

- **api**: Chat without signing in on datasets that allow it
  ([`234c0d7`](https://github.com/cBioPortal/cell-explorer-py/commit/234c0d724c87f2182c4ff5e76eae0e9072a8ee42))

- **api**: Keep anonymous conversations when signing in
  ([`60ac95b`](https://github.com/cBioPortal/cell-explorer-py/commit/60ac95b49c3ed67b32e746dd59c0133e7604958f))

- **api**: Per-dataset anonymous_chat switch
  ([`59c2f57`](https://github.com/cBioPortal/cell-explorer-py/commit/59c2f57fb6c467f3129ef3f98a1e4aa234f0768e))

- **api**: Rate-limit chat without signing in
  ([`930ffa6`](https://github.com/cBioPortal/cell-explorer-py/commit/930ffa67d86caa301e497615edf8aca9b649d412))


## v0.14.0 (2026-11-10)

### Features

- **api**: Ask which account to use on the first sign-in after a sign-out
  ([`50c3db0`](https://github.com/cBioPortal/cell-explorer-py/commit/50c3db0b2957f1d171fc114a33cc09c33b6cab32))


## v0.13.0 (2026-11-06)

### Features

- **api**: Expose ACCESS_CONTACT on /api/info
  ([`216631f`](https://github.com/cBioPortal/cell-explorer-py/commit/216631f7d78ac005c73789bc67ba4cb38c77e6e6))

- **api**: Return 401/403 for inaccessible private datasets
  ([`4d0fc45`](https://github.com/cBioPortal/cell-explorer-py/commit/4d0fc452491b3ed24f606b685e663855b9653c7a))

- **api**: Set CloudFront signed cookies on the browser from /access
  ([`f1b16f7`](https://github.com/cBioPortal/cell-explorer-py/commit/f1b16f72f018433705bafa2b25c487d06c3f99a0))


## v0.12.0 (2026-10-23)

### Features

- **api**: Return to the page login started from
  ([#211](https://github.com/cBioPortal/cell-explorer-py/pull/211),
  [`c24d88b`](https://github.com/cBioPortal/cell-explorer-py/commit/c24d88b84c708914db8b4274c9853009b3116458))


## v0.11.0 (2026-10-21)

### Features

- **api**: Log to stderr as well as the rotating file
  ([`9c9e059`](https://github.com/cBioPortal/cell-explorer-py/commit/9c9e059260c33b678899cea0e984df9029eb3200))


## v0.10.0 (2026-10-20)

### Bug Fixes

- **api**: List datasets, collections and datasources oldest first
  ([`fca4c1e`](https://github.com/cBioPortal/cell-explorer-py/commit/fca4c1eac32f7c58b986ef501bf36ccbd122583b))

### Features

- **api**: Add a SQLite-to-Postgres catalog copy command
  ([`7e73a7d`](https://github.com/cBioPortal/cell-explorer-py/commit/7e73a7d5dcfa72bae1e66a825a4f84b45bb061a2))


## v0.9.0 (2026-10-20)

### Bug Fixes

- **api**: Describe obs columns from metadata, not cell data
  ([`a750163`](https://github.com/cBioPortal/cell-explorer-py/commit/a750163af328f4268be66bf10d205cfd06ad1a9d))

- **api**: Make the models match the migrated schema
  ([`45b1134`](https://github.com/cBioPortal/cell-explorer-py/commit/45b11349921296cf0231765c8f379fe26a742887))

### Features

- **api**: Support Postgres as the catalog database
  ([`fe5181f`](https://github.com/cBioPortal/cell-explorer-py/commit/fe5181f2c81ceecbecbdf3d4c3c9444680be2529))


## v0.8.0 (2026-10-12)

### Build System

- **deps**: Raise anndata and pydantic-settings floors to what the code needs
  ([`1e39874`](https://github.com/cBioPortal/cell-explorer-py/commit/1e39874a08cf8a7a71eb69d613cf3ebd0fdc26d4))

### Features

- **api**: Accept and return collection attribution in the admin API
  ([`398c996`](https://github.com/cBioPortal/cell-explorer-py/commit/398c996fc43e802563c548db46aa2a5fca6ef323))

- **api**: Add license and source attribution columns to collections
  ([`8f7c721`](https://github.com/cBioPortal/cell-explorer-py/commit/8f7c72168ee8ac135f0e934daff3b67e2b5b5ded))

- **api**: Serve collection attribution on collections and dataset refs
  ([`d18e224`](https://github.com/cBioPortal/cell-explorer-py/commit/d18e2243e845ce7c423c28212fa29c37e254a802))

### Testing

- **api**: Pin null attribution on an unattributed collection's dataset ref
  ([`aab71b0`](https://github.com/cBioPortal/cell-explorer-py/commit/aab71b0719acbea03c34c23be6dec7120cac45bc))


## v0.7.0 (2026-09-29)

### Bug Fixes

- **branding**: Answer HEAD on brand assets
  ([`c20f677`](https://github.com/cBioPortal/cell-explorer-py/commit/c20f67701c4b2b69dd06590df1a8a100a2733014))

- **branding**: Cap asset filename length so a stat cannot raise out of load
  ([`d6bbb02`](https://github.com/cBioPortal/cell-explorer-py/commit/d6bbb02e449096ded1f4fffdc958d2f4c94f0961))

- **branding**: Catch UnicodeDecodeError and PermissionError in load_brand
  ([`7925e27`](https://github.com/cBioPortal/cell-explorer-py/commit/7925e271f4fbee06de3e311106b9d2060434b2eb))

- **branding**: Never raise out of create_app on a malformed shell
  ([`f400235`](https://github.com/cBioPortal/cell-explorer-py/commit/f4002355fcbee9b09321c28e6b0eb8828ea4036a))

- **branding**: Never raise out of create_app on an unreadable BRAND_DIR
  ([`2d22f84`](https://github.com/cBioPortal/cell-explorer-py/commit/2d22f846504e1d4ffb259176e2380e871fdcc460))

- **branding**: Percent-encode brand asset filenames in generated URLs
  ([`7cab5d2`](https://github.com/cBioPortal/cell-explorer-py/commit/7cab5d2631a6a17a9ddcc4d234ede2faca3fb0df))

- **branding**: Serve only the assets brand.json references
  ([`f7bb2e5`](https://github.com/cBioPortal/cell-explorer-py/commit/f7bb2e549fe2879d43a02c32855d9bbd46cd6829))

- **branding**: Stricter asset filename validation and favicon test coverage
  ([`5c0939e`](https://github.com/cBioPortal/cell-explorer-py/commit/5c0939e6b8c9777ba341be30c17e39815ffc2a63))

- **branding**: Type BrandInfo colors and expose logo alt text
  ([`bf05c26`](https://github.com/cBioPortal/cell-explorer-py/commit/bf05c26aa193faad4fda17de160c956c1dd4d8e5))

### Chores

- **branding**: Tighten the title anchor, hoist the logger, ignore package data
  ([`b892faa`](https://github.com/cBioPortal/cell-explorer-py/commit/b892faacc1e39a85dbda20fa47b4abc97fcd09d6))

### Features

- **branding**: Add brand config model with per-field validation
  ([`9ed2feb`](https://github.com/cBioPortal/cell-explorer-py/commit/9ed2feb31f6bbf18c60890caf849f1b9f4d3b062))

- **branding**: Add BRAND_DIR setting and load brand at startup
  ([`c93c3c3`](https://github.com/cBioPortal/cell-explorer-py/commit/c93c3c3b8eeaff02324f1b1baf5e1fbfbed04460))

- **branding**: Expose brand config on /api/info
  ([`3ac5353`](https://github.com/cBioPortal/cell-explorer-py/commit/3ac535345c7a76784cfc2a918235ce0e742724b6))

- **branding**: Load and validate a brand bundle from BRAND_DIR
  ([`92648cf`](https://github.com/cBioPortal/cell-explorer-py/commit/92648cfbc3ee38dddc3cb076f04fc66ae008f5c0))

- **branding**: Serve brand bundle assets at /brand/
  ([`7ed2823`](https://github.com/cBioPortal/cell-explorer-py/commit/7ed2823e4353bb208908526b5faa4cd9a1bc4a92))

- **branding**: Template brand into index.html and site.webmanifest
  ([`b12039a`](https://github.com/cBioPortal/cell-explorer-py/commit/b12039a3e35c0c6149a6525f7850601fa2f1905f))

### Performance Improvements

- **branding**: Cache brand assets briefly and give the shell an ETag
  ([`cc77b8e`](https://github.com/cBioPortal/cell-explorer-py/commit/cc77b8edf3521cb7452b0a4387121512a0840a2b))

### Testing

- **branding**: Pin the anchor-miss log and the manifest decode fallback
  ([`99cb9cb`](https://github.com/cBioPortal/cell-explorer-py/commit/99cb9cb78c895bf79c05d5f29f90d9ade216923c))


## v0.6.0 (2026-09-25)

### Bug Fixes

- Address final code review findings on dataset metadata harvester
  ([`2db055a`](https://github.com/cBioPortal/cell-explorer-py/commit/2db055a7bbe3cec7a02142461e7bb21da858b2d0))

- Catch all mint-credential exceptions in metadata harvester, not just CredentialError
  ([`1bb0fc2`](https://github.com/cBioPortal/cell-explorer-py/commit/1bb0fc22a83fcda2f6a2d3599d4ff4e5da22d1f2))

- Close only_stale coverage gap and 0-hours truthiness bug
  ([`77e006b`](https://github.com/cBioPortal/cell-explorer-py/commit/77e006bda913bebd38da0d32556ce3b4ad809abf))

- Read v2 column dtype from .zarray, harden over-cap test
  ([`899271a`](https://github.com/cBioPortal/cell-explorer-py/commit/899271a7036ca47eadd4b179ab2c392c7814a4df))

- Reject partially-populated metadata rows, not just null timestamps
  ([`02de6a4`](https://github.com/cBioPortal/cell-explorer-py/commit/02de6a4090ed9ff9acac7c77a388fb1dbb26f9bf))

- Resolve facet identity in chat context, document producer split
  ([`76c480e`](https://github.com/cBioPortal/cell-explorer-py/commit/76c480e3750e5bb0fb6436951b6c7cdc37c655fd))

- Return empty obs_facets when consolidated metadata is absent
  ([`27386ac`](https://github.com/cBioPortal/cell-explorer-py/commit/27386ac08713ffdfdc8c4ef390e79e1d2d1dd648))

- Serve dataset metadata on the collection detail route
  ([`9128cc5`](https://github.com/cBioPortal/cell-explorer-py/commit/9128cc5bd94a0367d283f08ee0ec614c9f589033))

### Documentation

- Document every setting, and test that it stays that way
  ([`08bca1c`](https://github.com/cBioPortal/cell-explorer-py/commit/08bca1ce9667d2715193b1a0cf347cd854e63b4f))

### Features

- Add admin endpoint listing unmapped obs columns
  ([`c25c5fb`](https://github.com/cBioPortal/cell-explorer-py/commit/c25c5fbf48ed31e14efe74a9a7b91d8e515116b4))

- Add admin metadata refresh endpoints
  ([`98b50fa`](https://github.com/cBioPortal/cell-explorer-py/commit/98b50fa8b1403ef5582c04afaef13d9f024de310))

- Add canonical facet definitions and column resolution
  ([`15736ce`](https://github.com/cBioPortal/cell-explorer-py/commit/15736ce335f64d576353ac2cfad4f5def44b24e9))

- Add dataset metadata harvester
  ([`d15a11f`](https://github.com/cBioPortal/cell-explorer-py/commit/d15a11f25f7fc5fb47331ea5b83364657c4db601))

- Add dataset_metadata table
  ([`a98dd19`](https://github.com/cBioPortal/cell-explorer-py/commit/a98dd197cd8325f44beb45ca724a24d93b3e2775))

- Add zarr store metadata extractor
  ([`082a614`](https://github.com/cBioPortal/cell-explorer-py/commit/082a614b4fd215890f888e95d031b0f1dd964f20))

- Harvest obs facet values from consolidated metadata
  ([`d4918ac`](https://github.com/cBioPortal/cell-explorer-py/commit/d4918ac96915b57888c5f0474b83a3528993d8eb))

- Harvest store metadata on dataset create and update
  ([`c188c1d`](https://github.com/cBioPortal/cell-explorer-py/commit/c188c1ddb0a6a19b2f5afcac6e4acd87c0ab8e2f))

- Persist harvested obs facet values
  ([`fe9172c`](https://github.com/cBioPortal/cell-explorer-py/commit/fe9172c9f6b31f2ba9c4257e0e1eefdeb4dae4dd))

- Serve a Google Analytics measurement id from /api/info
  ([`c6001db`](https://github.com/cBioPortal/cell-explorer-py/commit/c6001dba7c8a008d923dfce637f2975cee49785c))

- Serve harvested store metadata from the dataset API
  ([`afaa992`](https://github.com/cBioPortal/cell-explorer-py/commit/afaa9925adf2dee1ca58290f7589c8502c88f0c9))

- Serve obs columns with resolved facet identity
  ([`724a7ed`](https://github.com/cBioPortal/cell-explorer-py/commit/724a7edf960e512eef0488defc66fabf8cb90515))

### Refactoring

- Move credential_to_headers into credentials service
  ([`1da9828`](https://github.com/cBioPortal/cell-explorer-py/commit/1da9828c67b7b4b75ffb82413d4d597f07e53698))

- Remove unused unmapped_columns helper
  ([`7f26096`](https://github.com/cBioPortal/cell-explorer-py/commit/7f26096196b839c61a1bf2b797f1b24b3951b0e1))

- Share ObsColumnInfo between chat and catalogue responses
  ([`9ac958b`](https://github.com/cBioPortal/cell-explorer-py/commit/9ac958bc5a2c25e85235ade3911bff6ef096147d))

### Testing

- Cover CredentialError to CredentialMintError conversion for credential_to_headers
  ([`1aadc23`](https://github.com/cBioPortal/cell-explorer-py/commit/1aadc23ee12f502bad07a75b55d5ee55b97dcad0))

- Cover the empty-obs_facets fallback response branch
  ([`be9d70e`](https://github.com/cBioPortal/cell-explorer-py/commit/be9d70ee9e5969ce5a702c0f6bf8eaddbd60939b))


## v0.5.1 (2026-08-21)

### Bug Fixes

- **static**: Serve root-level public assets instead of index.html
  ([`4864fba`](https://github.com/cBioPortal/cell-explorer-py/commit/4864fba3280792af993ad6c8f80a0b8671289b7f))


## v0.5.0 (2026-08-14)

### Bug Fixes

- Cover authenticated visibility and scope detail query to collection
  ([`e7de9d4`](https://github.com/cBioPortal/cell-explorer-py/commit/e7de9d403bd2b9552a47724d66ea70aaa9d8b105))

### Chores

- **auth**: Remove dead oidc_issuer_url alias; note Entra audience in .env.example
  ([`24f2713`](https://github.com/cBioPortal/cell-explorer-py/commit/24f2713eac96624d7166192211c9650874cb9d0d))

### Features

- Add admin CRUD for collections
  ([`5e50e80`](https://github.com/cBioPortal/cell-explorer-py/commit/5e50e80afdf5793319d642a3fab789c685b23006))

- Add Collection model and datasets.collection_id
  ([`7a49b55`](https://github.com/cBioPortal/cell-explorer-py/commit/7a49b5525c107746bf766c50654a675ae301d5d6))

- Add public collection endpoints
  ([`8d917f6`](https://github.com/cBioPortal/cell-explorer-py/commit/8d917f67d68a76f1985927247c20702a68e52329))

- Include collection in dataset responses
  ([`68e27d5`](https://github.com/cBioPortal/cell-explorer-py/commit/68e27d5d625f1bc60235ca46d9b0fd657487fe57))

- **auth**: Add generic OidcClient (discovery + configurable role claims)
  ([`de77344`](https://github.com/cBioPortal/cell-explorer-py/commit/de773446f7f7d5a6fa2dcbd52c09909314c65d64))

- **auth**: Add provider presets + resolved OIDC settings (backward-compatible)
  ([`7e0d152`](https://github.com/cBioPortal/cell-explorer-py/commit/7e0d15261bd4d47a774d0b32557ed4a11ab79345))

### Refactoring

- **auth**: Cut over to OidcClient (app.state.oidc); remove keycloak module
  ([`aa0847d`](https://github.com/cBioPortal/cell-explorer-py/commit/aa0847d1730b7dbb19796b64c2010625ff38e242))

### Testing

- Cover get_dataset populated and null collection paths
  ([`da1f4d6`](https://github.com/cBioPortal/cell-explorer-py/commit/da1f4d67c4af191d80a80fa05301315d10de1ca5))


## v0.4.0 (2026-07-20)

### Features

- **api**: Add nullable default_view JSON column to Dataset
  ([`583a5f8`](https://github.com/cBioPortal/cell-explorer-py/commit/583a5f8f450f7fd184221e52b4786e0b844eacfb))

- **api**: Add validate_default_view (reuse AppConfig + v1 guard + cross-field)
  ([`a4722c6`](https://github.com/cBioPortal/cell-explorer-py/commit/a4722c6e10d3ceae49618549ac41aa1fe56034aa))

- **api**: Admin create/update default_view with validation; DRY admin response
  ([`dc6bb09`](https://github.com/cBioPortal/cell-explorer-py/commit/dc6bb091a335b240d30f39565c9f197871bade18))

- **api**: Expose default_view in public DatasetResponse
  ([`71706ec`](https://github.com/cBioPortal/cell-explorer-py/commit/71706eca4b632ff5a4b6c86440d9886720d02286))


## v0.3.0 (2026-07-10)

### Chores

- **api**: Declare cryptography dependency explicitly
  ([`f5f3030`](https://github.com/cBioPortal/cell-explorer-py/commit/f5f303066a0c1ccac129e8e47c570c08aecdea82))

### Features

- **api**: Implement CloudFront signed-cookie minting
  ([`2538e0c`](https://github.com/cBioPortal/cell-explorer-py/commit/2538e0c0f005237ca0f98cced4fe33d652f69e38))

- **api**: Pass bedrock_region when constructing the LLM client
  ([`d533e1b`](https://github.com/cBioPortal/cell-explorer-py/commit/d533e1b16e6c1245cdef64169b4a94f42e20f35d))

- **tools**: Describe_var_column + var_columns in dataset schema
  ([`c578231`](https://github.com/cBioPortal/cell-explorer-py/commit/c578231426d0307c841bc8c4c39ae60a60337ce7))

- **zarr-adapter**: Recognize 'gene' as a gene-symbol column candidate
  ([`42ef311`](https://github.com/cBioPortal/cell-explorer-py/commit/42ef311456317a4685718ccb1b798f2f68cce3b3))

### Testing

- **api**: Harden cloudfront tests (expiry range, partial-env) + catch UnsupportedAlgorithm
  ([`f57d210`](https://github.com/cBioPortal/cell-explorer-py/commit/f57d210deb58b481561b917889382c4c9594e338))


## v0.2.0 (2026-05-21)

### Bug Fixes

- Add CORS headers to CLI callback server for cross-origin POST
  ([`9aa8df9`](https://github.com/cBioPortal/cell-explorer-py/commit/9aa8df9c28907526bbf6d2a893ccbec244d79fc9))

- Add response_model to auth endpoints for OpenAPI spec
  ([`ca32c17`](https://github.com/cBioPortal/cell-explorer-py/commit/ca32c1715810e1eb0baa98d21a8a95ae26479131))

- Always register auth routes (501 when disabled) and guard SPA catch-all for /api/* paths
  ([`0aa198c`](https://github.com/cBioPortal/cell-explorer-py/commit/0aa198ca4899745f3ab9f675c61b5db89b770bdd))

- Respect X-Forwarded-Host/Proto headers in auth redirect URIs
  ([`b1b0baa`](https://github.com/cBioPortal/cell-explorer-py/commit/b1b0baa5cfeb9b24a1d0c775b3a726abe66ca61b))

- Revert to standard aud validation with Keycloak audience mapper
  ([`261100a`](https://github.com/cBioPortal/cell-explorer-py/commit/261100ad619809316c3da3faefe508cbf80769b4))

- Validate azp instead of aud, disable secure cookies on localhost
  ([`a5128f1`](https://github.com/cBioPortal/cell-explorer-py/commit/a5128f186b5f9f9bbef8b869672c371f358c4e9b))

- **api**: Add PUT, DELETE and Authorization header to CORS config
  ([`87c5e7a`](https://github.com/cBioPortal/cell-explorer-py/commit/87c5e7a3d6a79506eb6cd556a5173b597c493a1c))

- **api**: Address code review findings
  ([`74e3b48`](https://github.com/cBioPortal/cell-explorer-py/commit/74e3b480d84ca2b81aa65eae30c33513f6e7e736))

- **api**: Align prompt_addendum order with ORM + tighten test coverage
  ([`507531a`](https://github.com/cBioPortal/cell-explorer-py/commit/507531a286ebf12a71d9795d54eaffead96f62b5))

- **api**: Prompt_addendum column uses sa.Text per code review
  ([`65af09f`](https://github.com/cBioPortal/cell-explorer-py/commit/65af09faabcf32d84d1e85d40540da7f7ede4047))

- **api**: Read database URL from app settings in alembic env.py
  ([`e94d04d`](https://github.com/cBioPortal/cell-explorer-py/commit/e94d04da95e836706448c955d6010b1cca9e7991))

- **api**: Set cookie secure flag based on request protocol, not hostname
  ([`9063ef7`](https://github.com/cBioPortal/cell-explorer-py/commit/9063ef77bc8152fd8e9e25e45147980f75dfae00))

- **api**: Set refreshed token cookies on /me response
  ([`50820f4`](https://github.com/cBioPortal/cell-explorer-py/commit/50820f4d07726cd9fb4936d65b211d29f1f9b777))

- **api**: Standardize chat feedback timestamps via _utcnow
  ([`d295eec`](https://github.com/cBioPortal/cell-explorer-py/commit/d295eec95348675bc6ccbc9923809a4c854a83d1))

- **auth**: JWT leeway + pure-ASGI token refresh middleware
  ([`18c0a1f`](https://github.com/cBioPortal/cell-explorer-py/commit/18c0a1fd8789267b1d15dd22ba981c903d6bb8d8))

- **auth**: Refresh tokens when access cookie is missing
  ([#68](https://github.com/cBioPortal/cell-explorer-py/pull/68),
  [`0d15c97`](https://github.com/cBioPortal/cell-explorer-py/commit/0d15c978d2e88a0f0feceb086e1e53e6956854a2))

- **chat**: Address review feedback for A4
  ([`60e962a`](https://github.com/cBioPortal/cell-explorer-py/commit/60e962a7082ed984419a868a4ea7f25d2ef2ae60))

- **chat**: Persist assistant placeholder when turn fails
  ([`de0960f`](https://github.com/cBioPortal/cell-explorer-py/commit/de0960f8b4f421d5764ba5235e1fd96f8b15c722))

- **cli**: Resolve decode_column return types and user display name
  ([`f0b61ef`](https://github.com/cBioPortal/cell-explorer-py/commit/f0b61ef5a88e6853a62e95efc1ebe9ec7755be01))

- **cli**: Use a single asyncio.Runner for the whole REPL session
  ([`f53072b`](https://github.com/cBioPortal/cell-explorer-py/commit/f53072bbb313f5fe258f3c75d0eff62f8656f9e7))

- **cli**: Use asyncio.Runner for 'ask' command (matches REPL fix)
  ([#59](https://github.com/cBioPortal/cell-explorer-py/pull/59),
  [`c8c3455`](https://github.com/cBioPortal/cell-explorer-py/commit/c8c3455756b47a27060f9a62e736cde4330e8a2a))

- **cli) + feat(zarr-access**: Asyncio.Runner for 'ask', plus opt-in HTTP tracing
  ([#59](https://github.com/cBioPortal/cell-explorer-py/pull/59),
  [`c8c3455`](https://github.com/cBioPortal/cell-explorer-py/commit/c8c3455756b47a27060f9a62e736cde4330e8a2a))

- **db**: Enable SQLite foreign_keys pragma on every connection
  ([`8acb356`](https://github.com/cBioPortal/cell-explorer-py/commit/8acb356b0307d4000b27969eae14d81c15f5b9c6))

- **threads**: Address review feedback for A3
  ([`6979c55`](https://github.com/cBioPortal/cell-explorer-py/commit/6979c55504d89e7fcde0a73c7e72c8f748454246))

- **zarr_adapter**: Auto-detect gene symbol column, do column-wise X reads
  ([`1a9b51a`](https://github.com/cBioPortal/cell-explorer-py/commit/1a9b51a89e3a2f64be9563595fc5207ed581ccd2))

### Chores

- Add Makefile with common dev commands
  ([`15b8da9`](https://github.com/cBioPortal/cell-explorer-py/commit/15b8da96c403f15020f8ed1b472d40a301c0b6ea))

- Add OpenAPI tags to group endpoints by section
  ([`3a113da`](https://github.com/cBioPortal/cell-explorer-py/commit/3a113da8d73b021b6905023adc98d304fecce09e))

- Add pyjwt and httpx dependencies for auth
  ([`129e787`](https://github.com/cBioPortal/cell-explorer-py/commit/129e787426f3df0e38b93a15e2c9d4ce45f88e8f))

- Keep semantic-release in 0.x range
  ([`3b49bbd`](https://github.com/cBioPortal/cell-explorer-py/commit/3b49bbdd2ccbee1c1dbe8ce3072d1a1af2a1a069))

- Switch pytest to importlib import mode for monorepo
  ([`b81b6b2`](https://github.com/cBioPortal/cell-explorer-py/commit/b81b6b29d0a26b7d93df2d26a212e8b0012439c1))

- **api**: Declare cell-explorer-agent and zarr-access as workspace deps
  ([#66](https://github.com/cBioPortal/cell-explorer-py/pull/66),
  [`e2fe9d0`](https://github.com/cBioPortal/cell-explorer-py/commit/e2fe9d0e48606023130d5a2984ae6f6bc948bb04))

### Documentation

- **api**: Clarify cache-key invariant covers prompt_addendum
  ([`11eb1e0`](https://github.com/cBioPortal/cell-explorer-py/commit/11eb1e07748c464e13c9c68a71bb6cd291283e43))

### Features

- Add /api/auth/cli-login endpoint with signed state
  ([`0318a2e`](https://github.com/cBioPortal/cell-explorer-py/commit/0318a2e6d9330d2e02c1668652e2a57f5c96c667))

- Add app data directory and rotating file logging
  ([`ba6df83`](https://github.com/cBioPortal/cell-explorer-py/commit/ba6df8320fab2ef9e36c933fae10de42368cc312))

- Add auth routes (login, callback, me, logout, token-exchange)
  ([`74279dc`](https://github.com/cBioPortal/cell-explorer-py/commit/74279dca66f3f0a32f8f1c0b0ade3ab4eb46bace))

- Add Keycloak and CORS settings to config
  ([`feb65ed`](https://github.com/cBioPortal/cell-explorer-py/commit/feb65eddea939dd251119a25ab37c6dc6d7cd4ff))

- Add Keycloak OIDC client with token validation
  ([`5803a59`](https://github.com/cBioPortal/cell-explorer-py/commit/5803a59aa41606f992bf95f748984e16002e4ce2))

- Add require_auth dependency for protected routes
  ([`4015448`](https://github.com/cBioPortal/cell-explorer-py/commit/40154483ad65f61754198cc7c3cd82fd417324e4))

- Add StrataZarrAccess adapter for strata-protocol
  ([`29b29a6`](https://github.com/cBioPortal/cell-explorer-py/commit/29b29a678a978c38f2f28aa108adca6e295ca52f))

- Add User model for auth
  ([`17616ed`](https://github.com/cBioPortal/cell-explorer-py/commit/17616ed20f7fe67acba386aaa2bc57a112bc0c35))

- AnnDataZarrAccess gene methods and obs_mask
  ([`3a71f43`](https://github.com/cBioPortal/cell-explorer-py/commit/3a71f433837ab30e6435b681a8c91731bc788d30))

- AnnDataZarrAccess obs_column + obs_columns translation
  ([`fcc8212`](https://github.com/cBioPortal/cell-explorer-py/commit/fcc82128858fa2fc035f98bfc9f000c4fce9dbf7))

- AnnDataZarrAccess skeleton (shape/attrs/obsm_keys/var_names)
  ([`d7bec10`](https://github.com/cBioPortal/cell-explorer-py/commit/d7bec10affdecb61df91195da48df4216af8ba7b))

- Branch /api/auth/callback on signed CLI state; return token HTML
  ([`883b646`](https://github.com/cBioPortal/cell-explorer-py/commit/883b646461006880ad2e32ab7360a03638184f63))

- CLI access-token refresh via Keycloak
  ([`26e8220`](https://github.com/cBioPortal/cell-explorer-py/commit/26e8220977f90ec62a816fea345ffa3dc3d1a368))

- CLI ask command (one-shot chat)
  ([`b0f8c93`](https://github.com/cBioPortal/cell-explorer-py/commit/b0f8c93f5e6bb9c0780cb9af0d2dc9340d7f02ff))

- CLI auth.json load/save at mode 0600
  ([`337855f`](https://github.com/cBioPortal/cell-explorer-py/commit/337855f43efdfa8cc86638ebef6fabede2b65919))

- CLI datasets command
  ([`456fc16`](https://github.com/cBioPortal/cell-explorer-py/commit/456fc162f1cd8264e443437df777d7af66b4425d))

- CLI event renderer
  ([`9c5787f`](https://github.com/cBioPortal/cell-explorer-py/commit/9c5787f25cb3d0bbd8a0d298f0d390d2140fcb5e))

- CLI local callback server for OAuth flow
  ([`c3b8266`](https://github.com/cBioPortal/cell-explorer-py/commit/c3b8266f55abce9984e5e93073992e362b4e3d89))

- CLI logout command
  ([`60f89bd`](https://github.com/cBioPortal/cell-explorer-py/commit/60f89bd26597ec82355e6a6a096f0a188d83e024))

- CLI repl command
  ([`e21b8db`](https://github.com/cBioPortal/cell-explorer-py/commit/e21b8dbf80b53f5a0dfd6756acbe9a1618c0ada8))

- CLI scaffold with login command
  ([`fc236cf`](https://github.com/cBioPortal/cell-explorer-py/commit/fc236cf2a1d7c261b71add3343d2d389333a6c12))

- Expose auth_enabled in /api/info response
  ([`88d4cf7`](https://github.com/cBioPortal/cell-explorer-py/commit/88d4cf7019c0095c2357049836b251c7ba09997c))

- Extract user_can_access into services/access.py
  ([`7e70d21`](https://github.com/cBioPortal/cell-explorer-py/commit/7e70d21f24eb920aedf0bee750de295706046870))

- Fetch Keycloak JWKS on app startup
  ([`3d488e7`](https://github.com/cBioPortal/cell-explorer-py/commit/3d488e7e492a9e4f0238472d9479e7c5f91b0458))

- Make_chat_agent factory with public path and error types
  ([`c9dd2d5`](https://github.com/cBioPortal/cell-explorer-py/commit/c9dd2d5642993891b2ecc622638512d60baba658))

- Row-selective atomic reads for compare_groups
  ([`ef0118b`](https://github.com/cBioPortal/cell-explorer-py/commit/ef0118b63c05e08bdfc5168fee0d3d4379b6d2b5))

- Scaffold cli/ package with errors module
  ([`f76cca6`](https://github.com/cBioPortal/cell-explorer-py/commit/f76cca68d32b5f913d3fe037d984581e97787938))

- Wire cell-explorer-chat script entry in cell-explorer-api
  ([`23d45b2`](https://github.com/cBioPortal/cell-explorer-py/commit/23d45b27682500e57f0a600d25afb14bc8cc85a9))

- Wire StrataZarrAccess into chat_session catalog construction
  ([`1e86bed`](https://github.com/cBioPortal/cell-explorer-py/commit/1e86bed20b52f11157e152c2c139c42c020210c2))

- **access**: Compute_chat_permission helper for global chat role gate
  ([`403dea1`](https://github.com/cBioPortal/cell-explorer-py/commit/403dea108dfb3da6d465b1ba2d2c1f748d1ee717))

- **admin**: Expose chat_enabled in dataset create/update/response
  ([`ddb71c9`](https://github.com/cBioPortal/cell-explorer-py/commit/ddb71c9e80dc6ebc9350356962355625dc745fa0))

- **agent**: Accept view_state on chat turns
  ([`2aec992`](https://github.com/cBioPortal/cell-explorer-py/commit/2aec992161cda43834bfb825213cbde44869cdfe))

- **agent**: Atomic-strata fast path for compare_groups when no coarse covers obs_column
  ([`53679fd`](https://github.com/cBioPortal/cell-explorer-py/commit/53679fd1ab9405232ee9147da117d14bc8f4b948))

- **agent**: Expose obs column values to ObsColumnInfo
  ([#63](https://github.com/cBioPortal/cell-explorer-py/pull/63),
  [`612528b`](https://github.com/cBioPortal/cell-explorer-py/commit/612528bbdd8f70c5c696a3670313f75d36006f32))

- **agent**: Thread prompt_addendum through DatasetContext
  ([`099a8ec`](https://github.com/cBioPortal/cell-explorer-py/commit/099a8ecb740a321d9bbe2112f6a61230360f70e5))

- **api**: /api/chat/{slug} routes — context + turns NDJSON streaming
  ([#64](https://github.com/cBioPortal/cell-explorer-py/pull/64),
  [`60c05dd`](https://github.com/cBioPortal/cell-explorer-py/commit/60c05ddd1e9b69e00e450fd6c47b2e7ca904f909))

- **api**: Add admin CRUD endpoints for datasources and datasets
  ([`3cf44e4`](https://github.com/cBioPortal/cell-explorer-py/commit/3cf44e4d79b577b15e1f8a29fb5df25216327fc2))

- **api**: Add Alembic setup with initial datasources/datasets migration
  ([`e543715`](https://github.com/cBioPortal/cell-explorer-py/commit/e54371534d00dfbb11c7f5c3cd5b7659688b45fc))

- **api**: Add async database engine and session factory
  ([`e917425`](https://github.com/cBioPortal/cell-explorer-py/commit/e917425f6dc6135d9bafea0ad5bbdccfbb5b6357))

- **api**: Add bearer auth to Swagger UI with persistent authorization
  ([`affface`](https://github.com/cBioPortal/cell-explorer-py/commit/affface8a34d6d9b4c5e981a17e3fa06eaed62d5))

- **api**: Add ChatFeedback SQLModel table
  ([`6719434`](https://github.com/cBioPortal/cell-explorer-py/commit/6719434395ed1a21422cac65223d0c53def817e4))

- **api**: Add credential minting service with http_token and cloudfront support
  ([`ec4db87`](https://github.com/cBioPortal/cell-explorer-py/commit/ec4db87309fe2336771fb795921e096049f6c5f6))

- **api**: Add database seed script for development
  ([`ad6db6f`](https://github.com/cBioPortal/cell-explorer-py/commit/ad6db6fa0177ccba5497aba45970e6ba29da1cf5))

- **api**: Add DATABASE_URL and ADMIN_API_KEY settings
  ([`36cdcc9`](https://github.com/cBioPortal/cell-explorer-py/commit/36cdcc987d9eccea580284c8ca1f39015053c265))

- **api**: Add dataset access endpoint with credential minting
  ([`67eda4a`](https://github.com/cBioPortal/cell-explorer-py/commit/67eda4a6996ab53056e6c3ffc2435412b6d51f5a))

- **api**: Add dataset discovery endpoints with role-based filtering
  ([`b95559b`](https://github.com/cBioPortal/cell-explorer-py/commit/b95559bcd11134728afb36ca19883c249d7376e1))

- **api**: Add Datasource and Dataset SQLModel table definitions
  ([`c2eea15`](https://github.com/cBioPortal/cell-explorer-py/commit/c2eea155ddb80367be58c3eba3ecd9a115901fde))

- **api**: Add datasource internal_base_url for split client/server URLs
  ([`c7e2c2d`](https://github.com/cBioPortal/cell-explorer-py/commit/c7e2c2d101b5f90fb9e5f6254f18bfcc31448e3a))

- **api**: Add GET /admin/datasets to list all datasets
  ([`64b34d2`](https://github.com/cBioPortal/cell-explorer-py/commit/64b34d20fbfb024ddaba5aedcc9c3f1c8ffc2868))

- **api**: Add KEYCLOAK_IDP_HINT env var for kc_idp_hint pass-through
  ([`20ebedd`](https://github.com/cBioPortal/cell-explorer-py/commit/20ebeddccb03a8aa24c281af488822fbcbf7c946))

- **api**: Add nullable prompt_addendum column to Dataset
  ([`dec9990`](https://github.com/cBioPortal/cell-explorer-py/commit/dec99908f81fe57567cc71bdec30efe2dce8beda))

- **api**: Add optional_auth dependency for dataset listing
  ([`5def2fd`](https://github.com/cBioPortal/cell-explorer-py/commit/5def2fd542e940e36a5b36629b242d3aa11045ba))

- **api**: Add require_admin dependency with API key and Keycloak support
  ([`1bef938`](https://github.com/cBioPortal/cell-explorer-py/commit/1bef938ca49511c69ed78982ba47206d704212bb))

- **api**: Add sqlmodel, alembic, aiosqlite dependencies
  ([`bb51a8f`](https://github.com/cBioPortal/cell-explorer-py/commit/bb51a8fb7423dd8caa5526f6c64fa57f28b6f28d))

- **api**: Admin endpoints accept + return prompt_addendum
  ([`6458b21`](https://github.com/cBioPortal/cell-explorer-py/commit/6458b2130529f9541fe4182528e34ec77a16a00f))

- **api**: Alembic migration for chat_feedback
  ([`c7aa2b7`](https://github.com/cBioPortal/cell-explorer-py/commit/c7aa2b75b9c21f8225d78062a362118a2b4834ca))

- **api**: DELETE /chat/.../messages/{id}/feedback
  ([`8fadf1d`](https://github.com/cBioPortal/cell-explorer-py/commit/8fadf1de1fc94350baff6a79591e70a85df97154))

- **api**: Embed caller's feedback in thread detail response
  ([`6fb2053`](https://github.com/cBioPortal/cell-explorer-py/commit/6fb2053f4dbad62d6bb19aa065227db53edfd1cc))

- **api**: Emit in-stream error event on mid-turn agent failure
  ([#64](https://github.com/cBioPortal/cell-explorer-py/pull/64),
  [`60c05dd`](https://github.com/cBioPortal/cell-explorer-py/commit/60c05ddd1e9b69e00e450fd6c47b2e7ca904f909))

- **api**: Expose ObsColumnInfo.values in /context response
  ([#64](https://github.com/cBioPortal/cell-explorer-py/pull/64),
  [`60c05dd`](https://github.com/cBioPortal/cell-explorer-py/commit/60c05ddd1e9b69e00e450fd6c47b2e7ca904f909))

- **api**: Flush Langfuse on lifespan shutdown
  ([`45239ef`](https://github.com/cBioPortal/cell-explorer-py/commit/45239ef1fbe2f895e3e7234b03febf6a7e1456c3))

- **api**: Gate chat on ANTHROPIC_API_KEY presence
  ([#69](https://github.com/cBioPortal/cell-explorer-py/pull/69),
  [`0b8e641`](https://github.com/cBioPortal/cell-explorer-py/commit/0b8e641acbda057608f01ea78684996f02f8399e))

- **api**: GET /api/chat/{slug}/context returns dataset context
  ([#64](https://github.com/cBioPortal/cell-explorer-py/pull/64),
  [`60c05dd`](https://github.com/cBioPortal/cell-explorer-py/commit/60c05ddd1e9b69e00e450fd6c47b2e7ca904f909))

- **api**: Make session cookie lifetimes configurable
  ([#67](https://github.com/cBioPortal/cell-explorer-py/pull/67),
  [`6dcc981`](https://github.com/cBioPortal/cell-explorer-py/commit/6dcc98135aeb47cb67db528b5f81fb2d16358e20))

- **api**: Map ChatSessionError subclasses to HTTP status codes
  ([#64](https://github.com/cBioPortal/cell-explorer-py/pull/64),
  [`60c05dd`](https://github.com/cBioPortal/cell-explorer-py/commit/60c05ddd1e9b69e00e450fd6c47b2e7ca904f909))

- **api**: Merge client roles with realm roles in decoded User
  ([`3cea7f9`](https://github.com/cBioPortal/cell-explorer-py/commit/3cea7f9e15b66fa55dadebba89dd31062d442fac))

- **api**: Pass telemetry_context from chat route into agent
  ([`dc52d54`](https://github.com/cBioPortal/cell-explorer-py/commit/dc52d547b9d7018d1258dfdc7e14a4ad8a80d0ed))

- **api**: POST /api/chat/{slug}/turns request validation
  ([#64](https://github.com/cBioPortal/cell-explorer-py/pull/64),
  [`60c05dd`](https://github.com/cBioPortal/cell-explorer-py/commit/60c05ddd1e9b69e00e450fd6c47b2e7ca904f909))

- **api**: POST /api/chat/{slug}/turns streams agent events as NDJSON
  ([#64](https://github.com/cBioPortal/cell-explorer-py/pull/64),
  [`60c05dd`](https://github.com/cBioPortal/cell-explorer-py/commit/60c05ddd1e9b69e00e450fd6c47b2e7ca904f909))

- **api**: PUT /chat/.../messages/{id}/feedback (happy path)
  ([`6bd931d`](https://github.com/cBioPortal/cell-explorer-py/commit/6bd931d934f13c216adbe09bbc4b995cb2652520))

- **api**: Scaffold chat router ([#64](https://github.com/cBioPortal/cell-explorer-py/pull/64),
  [`60c05dd`](https://github.com/cBioPortal/cell-explorer-py/commit/60c05ddd1e9b69e00e450fd6c47b2e7ca904f909))

- **api**: Switch http_token credential minting from HS256 to RS256
  ([`87ec115`](https://github.com/cBioPortal/cell-explorer-py/commit/87ec115080da9a3cfe98aa6c9a6746c88d9d0cf4))

- **api**: Wire database engine into app lifecycle with get_db dependency
  ([`b2b63d2`](https://github.com/cBioPortal/cell-explorer-py/commit/b2b63d2fad3e19a67f1fdbc5e5056a6201cd645e))

- **auth**: POST /api/auth/refresh endpoint
  ([`c163f7c`](https://github.com/cBioPortal/cell-explorer-py/commit/c163f7c61539c68a74a5b5256e01871708cdbecd))

- **chat**: /context optional_auth + permission field
  ([`944e176`](https://github.com/cBioPortal/cell-explorer-py/commit/944e17649299852fa4e0ec2aa7bb3ce32d821437))

- **chat**: /turns 403 on missing chat role; 404 on dataset chat-disabled
  ([`e5afff6`](https://github.com/cBioPortal/cell-explorer-py/commit/e5afff692f406c1bd4f766cba6597d6596141703))

- **chat**: /turns persists messages and emits thread_open
  ([`0916f13`](https://github.com/cBioPortal/cell-explorer-py/commit/0916f1397d4fe112310cf43ab661b3e4e2291799))

- **chat**: ChatDisabledError + make_chat_agent gate
  ([`129f990`](https://github.com/cBioPortal/cell-explorer-py/commit/129f990ee15266399c927dc10e1a4162ffadfe1e))

- **chat**: DELETE /threads/{id} — hard delete with cascade
  ([`b387014`](https://github.com/cBioPortal/cell-explorer-py/commit/b387014596fc42c4b00ff09c3ff9c064f22a245b))

- **chat**: Emit assistant message_id in done event
  ([`ef776d6`](https://github.com/cBioPortal/cell-explorer-py/commit/ef776d65c5e82e203a6394504bf5f37f9b280421))

- **chat**: Forward 👍/👎 feedback to Langfuse Scores
  ([`5d80616`](https://github.com/cBioPortal/cell-explorer-py/commit/5d80616f7847a8d903fc0b95d65ae17a35ba1a18))

- **chat**: GET /threads — list a user's threads on a dataset
  ([`71fc793`](https://github.com/cBioPortal/cell-explorer-py/commit/71fc793ea4802fc6e181c5a4aec97c96af84a24a))

- **chat**: GET /threads/{id} — load one thread's history
  ([`f95efb2`](https://github.com/cBioPortal/cell-explorer-py/commit/f95efb2da1b7c8eb5017e946dff401f503b3cb1d))

- **config**: Add chat_required_role setting; seed chat-enabled
  ([`e47647b`](https://github.com/cBioPortal/cell-explorer-py/commit/e47647b7a0061d6e7bbd98c8147ff2e487cc371b))

- **datasets**: Expose chat_enabled in DatasetResponse
  ([`87d6003`](https://github.com/cBioPortal/cell-explorer-py/commit/87d60036bc08c0baef0e1510c69d2c89816b9452))

- **db**: Add chat_threads and chat_messages tables
  ([`f859898`](https://github.com/cBioPortal/cell-explorer-py/commit/f85989846478731ef24d0a8371b5ac77e4252da3))

- **db**: Add Dataset.chat_enabled column
  ([`bcfdb7b`](https://github.com/cBioPortal/cell-explorer-py/commit/bcfdb7bdec86abbebe65baeca3bb57c5542f996b))

- **telemetry**: Capture Langfuse trace_id on assistant messages
  ([`b985f2e`](https://github.com/cBioPortal/cell-explorer-py/commit/b985f2eb73a15357a7a36edf1e3a54ca04fed7a5))

- **telemetry**: Use email as Langfuse user_id (fallback to sub)
  ([`27bf54f`](https://github.com/cBioPortal/cell-explorer-py/commit/27bf54f4ac913959a77fec72610dae636b0f332f))

- **threads**: Services/threads.py — create/list/load/append/delete
  ([`eef4091`](https://github.com/cBioPortal/cell-explorer-py/commit/eef4091208fda95762abde97a6349f3063231aa1))

- **zarr-access**: Add HTTP request tracing toggled by env var
  ([#59](https://github.com/cBioPortal/cell-explorer-py/pull/59),
  [`c8c3455`](https://github.com/cBioPortal/cell-explorer-py/commit/c8c3455756b47a27060f9a62e736cde4330e8a2a))

- **zarr-access**: Add var_columns() to ZarrAccess protocol
  ([`4291858`](https://github.com/cBioPortal/cell-explorer-py/commit/42918584ec05853bd8bd1a70b20f8f2a94c8388a))

### Performance Improvements

- **chat**: Cache DatasetContext in chat_session by (slug, updated_at)
  ([`7401cdc`](https://github.com/cBioPortal/cell-explorer-py/commit/7401cdcd778fa9f94c5ea702550c01d2291b4814))

- **chat**: Lightweight gating for /threads endpoints
  ([`e7caa38`](https://github.com/cBioPortal/cell-explorer-py/commit/e7caa38eebe659c6922240d6f53bb38091f87616))

- **zarr-access**: Read var_columns from AnnDataStore property
  ([`da83e06`](https://github.com/cBioPortal/cell-explorer-py/commit/da83e06de1c5fdf7e5cc159ff04d26af07a188d0))

### Refactoring

- **api**: Move token refresh cookies to middleware
  ([`0bf5512`](https://github.com/cBioPortal/cell-explorer-py/commit/0bf5512d8ac9c74f08af407f6c7ac0bb97d4e9a8))

- **api**: Use _set_token_cookies in middleware to avoid duplication
  ([`a8b1dc7`](https://github.com/cBioPortal/cell-explorer-py/commit/a8b1dc7123e3f3a8706f96fa39dbf7e7c969148c))

- **test**: Share route-test fixtures via conftest
  ([`13b6348`](https://github.com/cBioPortal/cell-explorer-py/commit/13b6348bd275e5e735d1d9b247a5846610134cdf))

- **test**: Use project create_engine in seeded_app fixture
  ([`4707ee8`](https://github.com/cBioPortal/cell-explorer-py/commit/4707ee87625724acb9add61a2a14633906f05ccc))

### Testing

- Cover make_chat_agent private + credential-failure paths
  ([`c077d46`](https://github.com/cBioPortal/cell-explorer-py/commit/c077d467a454a5457d078e24afa0f9c4d6c8b32d))

- **api**: Add test for refreshed token cookies on /me response
  ([`34828f3`](https://github.com/cBioPortal/cell-explorer-py/commit/34828f30ba0686f59ba8349bfe0fa4c8bc492c32))

- **api**: Assert refreshed cookie values match new tokens
  ([`fdb0aaf`](https://github.com/cBioPortal/cell-explorer-py/commit/fdb0aaf90e3379670718753c269af64bd1fdfd57))

- **api**: Tighten feedback comment isolation assertion
  ([`ac91430`](https://github.com/cBioPortal/cell-explorer-py/commit/ac9143086a42ccf94f91fd24251554bb20fb1abe))

- **api**: Upsert/ownership/validation tests for feedback PUT
  ([`86a6c1d`](https://github.com/cBioPortal/cell-explorer-py/commit/86a6c1d1709bfe1d164cad60fa05e7179866354e))

- **api**: Verify cookie secure flag based on protocol
  ([`07e7737`](https://github.com/cBioPortal/cell-explorer-py/commit/07e7737eee2271051ac77894fa026ca344bebac9))

- **auth**: Use exp=-60 so expired-token tests trip past the 30s leeway
  ([`7cfa513`](https://github.com/cBioPortal/cell-explorer-py/commit/7cfa513a2133a756ed27b1fcdf7aae09c9f4741e))


## v0.1.0 (2026-04-02)

- Initial Release
