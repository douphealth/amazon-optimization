using Workerd = import "/workerd/workerd.capnp";
const config :Workerd.Config = (
  services = [(name = "expiry-test", worker = (
    compatibilityDate = "2026-01-01",
    modules = [
      (name = "expiry.test.mjs", esModule = embed "expiry.test.mjs"),
      (name = "ace-expiry.mjs", esModule = embed "../infra/snippets/ace-expiry.mjs")
    ]
  ))]
);
