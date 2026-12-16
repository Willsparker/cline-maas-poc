# Stage 03: gateway and MaaS platform

The MaaS gateway is the single HTTPS entry point for clients: the OpenAI-compatible API
(`https://maas.example.com/v1/...`) and the MaaS API for API keys
(`https://maas.example.com/maas-api/...`). It is a Gateway API `Gateway`, served by a dedicated
Envoy proxy in `openshift-ingress`, separate from the default OpenShift router. Clients do not
reach it through a Route, unless you choose the `clusterip-route/` alternative.

| Directory | Content | Status |
|---|---|---|
| `gateway/base/` | GatewayClass, Gateway `maas-default-gateway` with a LoadBalancer Service, proxy resources, TLS Secret template | drafted, runs on the development cluster |
| `gateway/metallb/` | `base/` plus a fixed MetalLB address for the gateway Service | drafted, to test |
| `gateway/clusterip-route/` | `base/` with a ClusterIP Service behind a reencrypt Route on the default router | drafted, to test |
| `connectivity-link/` | Kuadrant instance, Authorino TLS | planned |
| `maas/` | PostgreSQL connection Secret templates, MaaS in the DataScienceCluster | planned |

## Choose how clients reach the gateway

```text
 base/, metallb/:    client --HTTPS--> gateway address (load balancer) --> Envoy --> maas-api, models
 clusterip-route/:   client --HTTPS--> router --reencrypt--> gateway Service (ClusterIP) --> Envoy --> ...
```

| | `base/` | `metallb/` (recommended without a cloud load balancer) | `clusterip-route/` |
|---|---|---|---|
| Entry point | Load balancer address from the platform | Dedicated address from a MetalLB pool | The default router |
| Needs | A platform that provides LoadBalancer Services | MetalLB Operator and instance, one free address on the node network | Nothing extra |
| DNS | Record for the hostname to the load balancer (created automatically only where OpenShift manages DNS) | A record for the hostname to the MetalLB address | Hostname under the apps wildcard, or a record to the router |
| Client certificate | `maas-gateway-tls` on the Gateway | `maas-gateway-tls` on the Gateway | The router's certificate |
| Listener hostname | Set | Set | None |

Check first whether the platform already provides load balancer addresses (read-only):

```bash
oc get svc -A --field-selector spec.type=LoadBalancer \
  -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,EXTERNAL:.status.loadBalancer.ingress
oc get csv -n metallb-system 2>/dev/null
```

Services with an external address mean `base/` is enough. Pending addresses and no MetalLB
mean `metallb/` (after installing MetalLB) or `clusterip-route/`.

Why `metallb/` is the recommended choice for clusters without a cloud load balancer:

- It is the standard Gateway API pattern (LoadBalancer Service, listener hostname), the same as
  the development cluster and the upstream default.
- The listener hostname is what MaaS and KServe use to build the model endpoint URLs.
- The gateway gets its own entry point, independent of the router.

Limitations of `clusterip-route/`:

- The upstream MaaS documentation describes this pattern, and the upstream setup script uses it
  for on-premises and disconnected clusters. The same documentation also marks it as not
  compliant with the Gateway API specification and a possible cause of unexpected behaviour.
- Without a listener hostname, endpoint URLs fall back to the Gateway's status address, which
  is the internal Service name. To test: the endpoint shown in the OpenShift AI dashboard and in
  `oc get llminferenceservice -n maas-models` (expected with this variant: an internal name,
  not `maas.example.com`).
- The router's default timeout is 30 seconds; `route.yaml` raises it to 10 minutes. To test:
  long non-streamed requests.

Sources: `red-hat-data-services/models-as-a-service`, branch `rhoai-3.5` (commit `a3e21ea`):
`docs/content/configuration-and-management/gateway-patterns.md`, `scripts/setup-gateway.sh`
(`INGRESS_MODE`), `deployment/base/networking/maas/maas-gateway-api.yaml`,
`maas-controller/pkg/controller/maas/providers_llmisvc.go` (`GetModelEndpoint`). Istio 1.28
`pilot/pkg/config/kube/gateway/deploymentcontroller.go` (ConfigMap keys `deployment`,
`service`). `openshift/metallb`, branch `release-4.22`, `controller/service.go`
(`metallb.io/loadBalancerIPs`).

## Prerequisites

- OpenShift 4.22 with Gateway API. Creating the GatewayClass makes the ingress operator install
  istiod in `openshift-ingress`. The istiod and proxy images come from
  `registry.redhat.io/openshift-service-mesh/` by digest, so they must be in the mirror
  (OpenShift Service Mesh 3 operator package). On the development cluster the ingress operator
  is configured with `servicemeshoperator3.v3.3.8` from a catalog named `redhat-operators`, but
  no Service Mesh Subscription was created. To test on an air-gapped cluster whose mirrored
  catalog has a different name: `oc get gatewayclass openshift-default` shows
  `ControllerInstalled=True` ("istiod ... installed").
- A TLS certificate for the hostname, issued by a CA the clients trust (`base/` and `metallb/`).
  The Dev Spaces workspaces must trust that CA.
- For `metallb/`: the MetalLB Operator and a `MetalLB` instance in `metallb-system`, and one free
  address on the node network that the clients can reach. On hosted control planes, MetalLB
  runs in the hosted cluster and the address must be on the network of its worker nodes.
- A DNS record for the hostname (see the table above).
- Service Mesh 2 is not installed.

## Apply and check

Replace the placeholders first: the hostname `maas.example.com` in `gateway.yaml` (and
`route.yaml`), and the address `192.0.2.10` in `metallb/`.

```bash
# TLS Secret for base/ and metallb/ (see gateway/base/tls-secret-template.yaml)
oc create secret tls maas-gateway-tls -n openshift-ingress \
  --cert=maas.example.com.fullchain.pem --key=maas.example.com.key

oc kustomize manifests/03-gateway-maas/gateway/metallb    # review
oc apply -k manifests/03-gateway-maas/gateway/metallb
```

Read-only checks:

```bash
oc get gatewayclass openshift-default
oc get gateway maas-default-gateway -n openshift-ingress
oc get svc maas-default-gateway-openshift-default -n openshift-ingress
oc get pods -n openshift-ingress -l gateway.networking.k8s.io/gateway-name=maas-default-gateway
oc get dnsrecord -n openshift-ingress     # only where OpenShift manages DNS
oc get route maas-gateway -n openshift-ingress   # clusterip-route/ only
```

Expected:

- The GatewayClass is `Accepted`, and the Gateway is `Programmed` with an address: the
  load balancer address for `base/` and `metallb/` (`192.0.2.10`), the internal Service name for
  `clusterip-route/`.
- The Service has type `LoadBalancer` with that external address, or `ClusterIP` for
  `clusterip-route/`. Two proxy pods are running.

From a client, after MaaS is installed (no API key needed):

```bash
curl -s https://maas.example.com/maas-api/health                         # {"status":"healthy"}
curl -s -o /dev/null -w '%{http_code}\n' https://maas.example.com/v1/models   # 401
```

If DNS is not ready yet, test against the address directly without changing DNS:
`curl --resolve maas.example.com:443:192.0.2.10 https://maas.example.com/maas-api/health`.

## Observed on the development cluster

Checked on 16 December 2026 (OpenShift 4.22.24 on AWS). The development cluster runs the
equivalent of `base/`, created on 10 December by following the community guide (see
[the development cluster reference](../../reference/dev-cluster/README.md#installing-the-maas-platform-on-the-development-cluster)):

- The Gateway is `Programmed`, with the conditions `LoadBalancerReady` and `DNSReady`. Its
  Service `maas-default-gateway-openshift-default` has type `LoadBalancer` with an AWS load
  balancer, separate from the load balancer of the default router. There is no Route for the
  gateway.
- The ingress operator created a DNSRecord (CNAME) for the listener hostname to that load
  balancer, because it manages the cluster's DNS zone on AWS.
- The listener uses the cluster's wildcard ingress certificate, issued by a public CA through
  cert-manager, so clients trust it without extra configuration. `/maas-api/health` returned
  200 with certificate verification, `/v1/models` without a key 401.
- The GatewayClass reports istiod v1.28.10 installed by the ingress operator. No Service Mesh
  Subscription or CSV exists on the cluster.
- The operator's own `data-science-gateway` (dashboard) uses the `clusterip-route/` pattern:
  a ClusterIP Service behind a reencrypt Route without `destinationCACertificate`.
- Differences from `base/`: the development Gateway also has a plain HTTP listener on port 80,
  its hostname is under the apps domain, and it uses the wildcard ingress certificate.

`metallb/` and `clusterip-route/` were only checked with `oc kustomize` and a server-side dry
run (the development cluster has no MetalLB).

## Authorization under load

Every model request passes an Authorino check before it reaches the model. Connectivity Link
configures the gateway's wasm module with a 200 ms deadline for that check and
`failureMode: deny`: a check that takes longer fails the request with HTTP 500 and a short
body, without reaching the model. Rate limit checks use 100 ms with `failureMode: allow`.
See the `kuadrant-maas-default-gateway` EnvoyFilter in `openshift-ingress` (read-only):

```bash
oc get envoyfilter -n openshift-ingress kuadrant-maas-default-gateway -o yaml \
  | grep -o '"auth-service":{[^}]*}'
```

Observed on the development cluster during the stage 07 benchmarks (one Authorino replica,
no resource requests, default log level):

- When 16 or 32 long requests started at the same moment, some checks missed the deadline
  and those requests failed with 500. Spreading the start of the requests over 10 seconds
  avoided it.
- A client that retries at once turns a few failures into a storm: a failed request returns
  in about 200 ms, the client sends the next one, and Authorino ran at about 12 CPU cores
  while almost every request failed. maas-api (API key validation) and PostgreSQL stayed fast.

For the target cluster, to test before the load tests:

- More Authorino replicas (`spec.replicas` of the Authorino resource in `kuadrant-system`;
  check whether the Kuadrant operator keeps the change) and a lower log level (`spec.logLevel`).
  Expected result: no HTTP 500 at 32 simultaneous requests.
- Whether the 200 ms deadline can be changed in this Connectivity Link release.
- Watch for HTTP 500 with upstream host `-` in the gateway access log, and for
  `gRPC status code is not OK` from `kuadrant_wasm_shim` in the gateway proxy log.
