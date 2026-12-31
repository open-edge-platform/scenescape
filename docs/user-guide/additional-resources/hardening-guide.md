# Scenescape Hardening Guide

## 1: Introduction

### Scope

This guide outlines the important security considerations for deploying, configuring, and operating Scenescape, and describes some of the steps that system integrators can take to optimize the security posture of their Scenescape installation.

Chapter 2 describes the primary network trust boundary around Scenescape, including a list of the network ports opened by Scenescape and the purpose of each port.

Chapter 3 describes the secrets and security assets created by Scenescape, including account passwords, keys, and TLS certificates, and some considerations for protecting those assets.

Chapter 4 describes the MQTT broker authentication and authorization flow in more detail, describing the centralized authentication system as well as the ACL functionality to restrict topic access to specific users.

Chapter 5 includes some notes for configuring the Apache modules bundled with Scenescape.

Chapters 6 and 7 list general suggestions and vetted external resources for hardening the Docker container runtime and Linux host system respectively. One of the main security design objectives of Scenescape is that its underlying software components come securely configured out of the box. Furthermore, Scenescape itself is designed to require minimal configuration during and after deployment. As such, the most important part of securing an Scenescape installation is actually securing the computer platforms atop which Scenescape is deployed.

Chapter 8 covers best practices for securing third-party API keys when integrating external services into Scenescape. It provides guidance on restricting API key permissions, rotating keys regularly, and monitoring usage to minimize the risk of exposure in the web client.

Chapter 9 discusses security features and improvements planned for upcoming releases of Scenescape.

### Audience

The intended audience for this document is system integrators and engineers who are responsible for defining, implementing, and validating an Scenescape installation.

## 2: Secure Networking Configuration

### Network trust boundary

The services comprising an Scenescape deployment communicate with one another over the network. By design, the container network used for internal communication is a trusted network, considered to be inside a trust boundary.

This means that, while most internal communication is still TLS-encrypted, internal services like the PostgreSQL database and the NTP server should not be exposed to clients outside the container network. The default Docker Compose deployment configuration does not expose these services to the outside, and the deployment configuration should not be modified to expose them.

The only Scenescape ports which should be exposed outside the boundary of the container network are enumerated in the following section.

### Ports used by Scenescape

The following table summarizes the network ports exposed by Scenescape’s services.

| Port | Service   | Purpose                                                                                 |
| ---- | --------- | --------------------------------------------------------------------------------------- |
| 443  | Apache    | HTTP server providing web interface, REST API, and websocket access to MQTT broker      |
| 1883 | Mosquitto | Main broker port, providing MQTT message bus access via a TLS-encrypted TCP connection. |

### Restricting Allowed Hosts

By default, Scenescape's Django web server is configured with `ALLOWED_HOSTS = ['localhost', '127.0.0.1', 'web.scenescape.svc.cluster.local', 'web.scenescape.intel.com']`, which
accepts HTTP requests from local network only. To allow accessing the application from a remote host, the `ALLOWED_HOSTS` setting
must be updated to include the hostname or IP address under which Scenescape is accessible.

Scenescape supports one variable for configuring host validation:

- `SCENESCAPE_ALLOWED_HOSTS`

Set `SCENESCAPE_ALLOWED_HOSTS` to a comma-separated list of allowed hostnames/IPs.

```bash
export SCENESCAPE_ALLOWED_HOSTS="<host-ip>"
```

For Docker Compose deployments, set it in repository-root `.env` and ensure the `web` service passes it through:

```yaml
environment:
  - SCENESCAPE_ALLOWED_HOSTS=${SCENESCAPE_ALLOWED_HOSTS}
```

For Kubernetes Helm deployments, set:

```yaml
web:
  allowedHosts: "<host-ip>"
```

#### Health check compatibility

After restricting hosts, probe requests must use an allowed Host header.

Use loopback URL plus explicit Host header in Docker Compose:

```yaml
healthcheck:
  test: "curl --insecure -H 'Host: localhost' -X GET https://127.0.0.1:443/api/v1/database-ready | grep 'true'"
```

Use the same approach for Kubernetes probes:

```yaml
readinessProbe:
  exec:
    command:
      - sh
      - -c
      - curl --insecure -s -H 'Host: localhost' https://127.0.0.1:443/api/v1/health

livenessProbe:
  exec:
    command:
      - sh
      - -c
      - curl --insecure -fsS -H 'Host: localhost' https://127.0.0.1:443/api/v1/health >/dev/null
```

#### Priority and fallback behavior

1. Use `SCENESCAPE_ALLOWED_HOSTS` when set.
2. Fall back to `['*']` only when `SCENESCAPE_ALLOWED_HOSTS` is not set (for development purposes).

## 3: Secret creation and management

### Scenescape TLS overview

Scenescape uses TLS for server authentication and to encrypt communication between services.

**Intel does not provide certificates.** The self-signed certificates generated by the default Docker Compose and Kubernetes deployments are intended for initial setup, not production use. Certificate and key management are the responsibility of the customer. For production, configure certificates issued and managed by your organization.

The following sections describe Scenescape's certificate-generation tooling and include technical information about TLS keys and certificates used by both deployment methods.

### Generating self-signed trust chain

For Docker Compose deployments, `make init-secrets` (also run by `make build-core` and `make build-all`) invokes the certificate-generation tooling. Its underlying command is:

```
make -C ./tools/certificates CERTPASS="${CERTPASS}"
```

The default build generates a random `CERTPASS`. If you need to issue additional certificates from the same CA later, retain the original `CERTPASS` securely; otherwise, generate a new CA and replace the corresponding trust chain and service certificates. Kubernetes deployments use the chart's cert-manager resources instead of this Docker Compose certificate command.

For a custom Docker Compose certificate workflow, set and securely retain your own `CERTPASS` when initially generating the CA. Do not delete the existing CA or certificate material unless you intend to replace the trust chain and redistribute the new CA certificate to all clients.

The default CA passphrase is not retained, so individual service certificates
cannot later be re-signed by that CA. Use `make certificate-check` to inspect
certificate lifetime and `make certificate-renew` to stage, validate, back up,
and replace the complete generated TLS trust set. The renewal command preserves
Django, database, MQTT, and service authentication credentials, then recreates
Compose services so they load the new files. Distribute the new CA certificate
to browsers, adapters, hierarchy peers, and other external clients.

Do not use `make clean-secrets` for certificate renewal. It removes unrelated
application credentials. Credential rotation is a separate operation and is not
performed by the certificate lifecycle tooling.

### Configuring the certificate generation tooling

The following `make` variables can be used with the certificate tooling, via `make -C ./tools/certificates VARIABLE1=foo VARIABLE2=bar`.

| Variable   | Purpose                                                                                                                                                            |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| SECRETSDIR | Location to place generated TLS assets. Defaults to `../../manager/secrets`.                                                                                       |
| HOST       | Hostname for generated certificate. Used alongside `CERTDOMAIN` to set certificate CN and DNS X509v3 SAN.                                                          |
| CERTDOMAIN | Domain name suffix for generated certificate. Used alongside `HOST` to set certificate CN and DNS X509v3 SAN. Defaults to `scenescape.intel.com`.                  |
| IP_SAN     | An IP address to use as the IP Address X509v3 subject alternative name. If set, the certificate or CSR will include the `IP Address` SAN configured to this value. |
| CERTPASS   | CA key password. Used to protect and later unlock the self-signed trust root.                                                                                      |

### Generating CSRs for later signing

By default, the built-in certificate generation tooling produces a trust chain composed of a self-signed root CA which issues certificates for each service. However, if your organization uses its own trust root, the certificate generation tooling can also produce CSRs that can be signed by your CA.

To generate CSRs, run the following command from the root Scenescape directory:

```
make -C ./tools/certificates deploy-csr
```

A CSR will be generated for each service and placed in the secrets directory, which defaults to `manager/secrets/` in the Scenescape repository but can be set with the SECRETSDIR variable.

Note that the parameters of these certificates are specified in `certificates/Makefile` and `certificates/openssl.cnf`. The following section gives an overview of the parameters used. Your CA may have different requirements for certificate parameters, which can be accomplished by modifying the relevant configuration or generation commands.

### Certificate and CSR parameters

- Keys used are elliptic-curve keys over the NIST P-384 curve (`secp384r1`).
- Signature algorithm is ECDSA with SHA384 (`ecdsa-with-SHA384`).
- Self-signed root CA lifetime is 1825 days (5 years).
- Service certificates are issued with a lifetime of 360 days (1 year).
- Service certificates are issued with a DNS X509v3 Subject Alternative Name matching the CN of the certificate, and additionally with an IP Address X509v3 SAN if specified.

![Scenescape certificate flow](../_assets/hardening/certflow.png)

### Scenescape Passwords

For Docker Compose deployments, set `SUPASS` before running `make deploy` or a demo target. This password is used by the web server for authentication. Sign in with username `admin` and the `SUPASS` value; it can be changed in the Admin panel after login. See [Deploy on Docker](../how-to-guides/deployment/deploy-docker.md).

For Kubernetes deployments, provide `SUPASS` as a Helm value; the chart creates a namespace-scoped Kubernetes Secret consumed by the web application. The chart also creates Secrets for generated service credentials, database settings, and certificate material. See [Deploy on Kubernetes](../how-to-guides/deployment/deploy-kubernetes.md).

Docker Compose's `make init-secrets` creates additional passwords, keys, and certificates under `manager/secrets`. These files are unique to that Scenescape instance. System integrators are responsible for protecting this directory and its contents.

Note that if multiple systems or virtual machines need to connect a given Scenescape instance, those systems must also utilize the same authentication mechanisms and credentials. The `manager/secrets` folder or the appropriate data (such as MQTT credentials) must be available on the container or system that is connecting to Scenescape.

#### Django

| Name              | Description                                        |
| ----------------- | -------------------------------------------------- |
| SECRET_KEY        | Django-specific key to protect the Django instance |
| DATABASE_PASSWORD | Password for the SQL database user used by Django  |

For Docker Compose, the Django `SECRET_KEY` and database credentials are created as part of `make init-secrets`, which is a prerequisite of `make build-core` and `make build-all`. For Kubernetes, the chart creates its Django Secret from Helm values. The Docker Compose generation logic resides in `manager/Makefile`.

For `SECRET_KEY` the following short Python script is used:

```
python3 -c 'import secrets; print("\x27"+ "".join([secrets.choice( "abcdefghijklmnopqrstuvwxyz0123456789!@#$%^&*(-_=+)") for i in range(50)]) + "\x27")'
```

`SECRET_KEY` is a Django-specific setting. As described in the Django documentation, this value should be unique per installation and should be kept secret. More information about the `SECRET_KEY` can be found here: <https://docs.djangoproject.com/en/4.0/ref/settings/#secret-key>

For `DATABASE_PASSWORD`, OpenSSL is used to generate a random 12-byte value, base64 encoded:

```
openssl rand -base64 12
```

For Kubernetes, supply the database password with the chart's `pgserver.password` value (the Kind Make workflow accepts it through `PGPASS`). The Helm chart stores it in a namespace-scoped Secret.

#### MQTT broker service accounts

Scenescape provisions service-account credentials at deployment time. For Docker Compose, the JSON credential files `*.auth` are generated by `make init-secrets` (a prerequisite of `make build-core` and `make build-all`) and stored in `manager/secrets`. For Kubernetes, equivalent credentials are stored as namespace-scoped Kubernetes Secrets rendered by the Helm chart. At runtime, `scenescape-init` creates the corresponding service accounts in the Django database.

**Default MQTT broker limitation:** the bundled Mosquitto configuration used by both Docker Compose and the Kubernetes chart sets `allow_anonymous true` and does not configure a password-authentication plugin or ACL file. Although the broker listener uses TLS, the generated service-account credentials are not enforced by this broker configuration; MQTT clients can connect anonymously. Keep the broker restricted to the trusted Scenescape network. For deployments that require MQTT client authentication and topic authorization, configuring and validating Mosquitto authentication and ACLs is the deployer's responsibility; the generated Django/Kubernetes credentials alone do not enable it.

The table below shows which files are created, the usernames of the service accounts contained in the files, and the purpose of the account.

| Name             | User        | Purpose                    |
| ---------------- | ----------- | -------------------------- |
| controller.auth  | scenectrl   | Scene controller           |
| browser.auth     | webuser     | Web UI client-side access  |
| calibration.auth | calibration | Camera calibration service |

For more information about security of the Mosquitto broker in Scenescape, including information about the ACL functionality, see the next chapter. For Mosquitto documentation, see: <https://mosquitto.org/documentation/>.

## 4: Mosquitto authentication, authorization, and ACLs

To authenticate to the broker and establish a connection, users must supply their username and password. Internally, the Mosquitto authentication plugin will call the Scenescape REST API endpoint `api/v1/auth`, which queries the database and allows broker access if the credentials are correct.

The Scenescape broker also uses the Mosquitto Access Control List (ACL) functionality, for fine-grained topic-level permissions. For each topic, each user account has one of four varying access levels, as described in the table below.

| Level | Description                                        |
| ----- | -------------------------------------------------- |
| 0     | Cannot subscribe or publish, no access. Default.   |
| 1     | Can subscribe, but not publish. Read-only access.  |
| 2     | Can publish, but not subscribe. Write-only access. |
| 3     | Can subscribe and publish. Full read-write access. |

When an account attempts to access a topic, the broker will call the `api/v1/aclcheck` API endpoint internally, which will check that user's ACL configuration in the database before granting or denying access to the topic.

The system service accounts as described in the prior section have a default set of ACLs defined in `docker/user_config.json`. Accounts which are Django superusers, such as the `admin` account created by default during deployment, have full read-write access to all topics. Otherwise, freshly created accounts have no access to the broker for any topic. To grant topic access to a specific account, make changes in the web UI admin panel.

## 5: Apache configuration

### mod_reqtimeout configuration

Scenescape's Apache web server comes preinstalled with the `mod_reqtimeout` plugin, which performs simple DoS attack mitigation, including prevention of the slow loris attack type and other DoS attacks which seek to tie up connection resources on the web server. `mod_reqtimeout` has some tunable parameters which may need to be modified for your environment.

> [!TIP]
> While Apache `mod_reqtimeout` provides a basic level of robustness, if your Scenescape
> installation is exposed to the open internet, you will likely need additional protection
> such as a web application firewall (WAF) or dynamic load balancer (DLB) in front of the web interface.

The `mod_reqtimeout` tunables can be changed via the `RequestReadTimeout` directive in `apache2.conf`. The directive syntax is as follows:

```
RequestReadTimeout [handshake=timeout[-maxtimeout][,MinRate=rate] [header=timeout[-maxtimeout][,MinRate=rate] [body=timeout[-maxtimeout][,MinRate=rate]
```

- `timeout` (seconds) is the amount of time a connection will remain open while a request completes. At the end of the timeout period, the connection will be closed.
- `MinRate` (bytes per second) is an optional parameter which allows the connection to remain open past the timeout period as long as data as being received at the given rate.
- `maxtimeout` (seconds) is an optional parameter which puts an upper bound on the `MinRate` extension. In other words, the connection will still be closed after `maxtimeout` expires even if data is still being transfered at `MaxRate`.

The default values for the directive are as follows:

```
RequestReadTimeout handshake=0 header=20-40,MinRate=500 body=20,MinRate=500
```

For more information, see the [Apache documentation](https://httpd.apache.org/docs/2.4/mod/mod_reqtimeout.html) on `mod_reqtimeout`.

### Request body limits

Apache rejects request bodies above a per-route ceiling with HTTP 413 before they reach Scenescape. The ceilings are defined in `manager/config/request-limits.conf`, which `000-default.conf` includes for both the HTTPS (port 443) and the HTTP (port 80, Kubernetes ingress) virtual hosts:

| Routes                                                                                                            | Ceiling                                                      |
| ----------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------ |
| Everything else                                                                                                   | 16 MiB                                                       |
| Scene, asset, camera and sensor create/update and scene import routes, multipart uploads only                     | 160 MiB                                                      |
| `/api/v1/scene`, `/api/v1/scene/<uuid>`, and its `mapping-artifacts` and `maps` resources, multipart uploads only | 520 MiB (the 512 MiB artifact limit plus multipart overhead) |
| `/api/v1/model-directory/`, multipart uploads only                                                                | 2 GiB - 1 (the largest value Apache accepts)                 |
| `/api/v1/mapping/` and `/api/v1/autocalibration/`                                                                 | 110 MiB (the services enforce 100 MB themselves)             |

The larger ceilings of the scene, asset, camera, sensor, import and model directory routes apply to multipart file uploads only: any other body (JSON, form-encoded) is limited to 16 MiB on those routes, because the REST parsers read it into memory. The mapping and autocalibration routes are the exception: they are proxied and bypass Django, and their 110 MiB ceiling applies to every body type. `DATA_UPLOAD_MAX_MEMORY_SIZE_MB` (default 16) only bounds form-encoded data and `request.body` in Django; it does not raise the Apache ceilings. To change a ceiling, edit `request-limits.conf` in a custom image, or mount your own copy over `/etc/apache2/sites-available/request-limits.conf`, and restart the web server.

### Backend certificate verification

Apache verifies the TLS certificates of the services it proxies (mapping, autocalibration and the MQTT broker WebSocket): the certificate must chain to the trusted CA and carry the host name Apache connects to. A backend that fails this check gets a generic error page.

- **Trusted CA:** mapping and autocalibration are trusted only through the deployment CA (`scenescape-ca.pem`). The broker uses that CA too, unless `--brokerrootcert` supplies another one, which then applies to the broker only.
- **Chain depth:** the broker section sets `SSLProxyVerifyDepth 1` (Apache's default), so the broker certificate must be signed directly by the trusted CA, as with the generated certificates. If your broker certificate is signed by an intermediate CA, increase the value in the `<Proxy "wss://broker...">` section of `default-ssl.conf` (Docker Compose, HTTPS on port 443) and of the block that `webserver-init` adds to `000-default.conf` (Kubernetes, HTTP on port 80), for example to `2` for one intermediate CA. A higher value accepts longer chains, so keep it as low as your PKI allows. The section only affects the broker; mapping and autocalibration keep the default.

## 6: Docker runtime hardening

### CIS Docker Benchmark

The Center for Internet Security (CIS) publishes a series of guides called the CIS Benchmarks. The CIS Benchmarks are secure configuration guides for popular software products and platforms.

The CIS Benchmark for Docker is a set of recommendations which can be applied to a Docker installation in order to improve its security posture.

### Docker Bench for Security

Docker, Inc. publishes an automated security benchmark, called Docker Bench for Security, which is based on the CIS Benchmark for Docker.

<https://github.com/docker/docker-bench-security>

To run the tests and produce a report which can be used to assess compliance against the CIS Benchmark for Docker, use the following commands on the container host:

```bash
git clone https://github.com/docker/docker-bench-security.git
cd docker-bench-security
sudo sh docker-bench-security.sh
```

Each item in the report corresponds to a specific recommendation in the CIS Benchmark. Note that some items cannot be tested automatically, but require manual checking.

> [!CAUTION]
> There is a version of Docker Bench for Security available as a container image on Docker Hub,
> but it is no longer updated by Docker, Inc. and is **4+ years out of date.** Do **_NOT_** use
> the version of the benchmark on Docker Hub. Always run the benchmark from the GitHub
> repository as shown above, or use the alternative instructions in the repository documentation
> to build and run your own Docker image variant of the benchmark.

## 7: Host system hardening

### CIS Benchmarks for Linux systems

Just as the CIS publishes a Benchmark guide for Docker installations, it also publishes Benchmarks for the most commonly used Linux distributions. The recommendations in CIS Benchmarks for Linux systems can be applied to the operating system and its services to improve its security posture.

#### Distributions with a CIS Benchmark

The following is a list of some of the common Linux distributions which have a CIS Benchmark guide available:

- AlmaLinux
- Amazon Linux
- CentOS
- Debian
- Fedora
- RHEL
- Rocky Linux
- SUSE
- Ubuntu

#### CIS Benchmark Profiles

CIS Benchmarks usually include a Level 1 and Level 2 Profile.

- Level 1 is a baseline hardened configuration which is intended to be “practical and prudent” and to provide a clear security benefit without significantly inhibiting the utility of the underlying platform.
- Level 2 is an extension of Level 1, not a standalone profile. Level 2 is intended for environments or use cases where security is paramount, but applying Level 2 recommendations may inhibit the utility or performance of the platform.

In general, we recommend applying recommendations from the Level 1 profile, as Level 2 recommendations may prevent Scenescape from working as intended.

For benchmarks which contain multiple types of profiles, such as the CIS Ubuntu Linux 22.04 LTS benchmark, we recommend applying the Level 1 Server profile.

#### Automating CIS Benchmark for Linux deployment

The CIS Benchmark guides for Linux distributions are comprehensive and detailed enough that applying the recommendations by hand would be a significant administrative burden.

If your enterprise already uses a configuration management system, talk to your IT administrators about applying the CIS recommendations to systems hosting Scenescape. Your configuration management system may come with CIS Benchmark configurations, or you may be able to license them from the Center for Internet Security.

If you don’t already have a configuration management system in place, the following options may be of interest to you.

##### OpenSCAP

OpenSCAP, a free and open-source security compliance solution, comes with configuration profiles for CIS benchmarks as part of its SCAP Security Guide profile collection.

<https://www.open-scap.org/getting-started/>

##### Ubuntu Security Guide

If your enterprise has an Ubuntu Pro subscription, the Ubuntu Security Guide utility that ships with Ubuntu 20.04 and later can be used to automatically apply CIS recommendations to an Ubuntu system.

<https://ubuntu.com/security/cis>

## 8: Securing Third-Party API Keys in the Web Client

When integrating third-party services (such as for geospatial mapping) into Scenescape, API keys may be required and could be exposed in the web client. To minimize risk:

- **Restrict API Key Permissions:** Generate API keys with the least privileges necessary. Limit allowed domains, IPs, or referrers where possible.
- **Rotate Keys Regularly:** Periodically update and replace API keys to reduce exposure from leaked or compromised keys.
- **Monitor Usage:** Use provider dashboards to track API key usage and set up alerts for suspicious activity.

### How the keys are delivered

The keys are supplied to the web container as the environment variables `GOOGLE_MAPS_API_KEY`, `MAPBOX_API_KEY` and `OHSOME_API_KEY` (see `sample_data/compose/compose.dl-streamer-example.yml`). Do not commit them to source control. `make deploy` regenerates the repository-root `.env` file and does not preserve these variables, so do not store them there. Export them in the environment of the shell that runs the deployment, loading them from your secret store or from an untracked file kept outside the repository (for example `set -a; . ~/scenescape-map-keys.env; set +a`).

| Provider        | Variable              | Reaches the browser?                                                                                                                                | Used for                                     |
| --------------- | --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------- |
| Google Maps     | `GOOGLE_MAPS_API_KEY` | Yes. Embedded in the scene create/update pages and sent in requests to `maps.googleapis.com` (Maps JavaScript API, Geocoding API, Maps Static API). | Geospatial map selection and map snapshots   |
| Mapbox          | `MAPBOX_API_KEY`      | Yes. Embedded in the scene create/update pages and used as the Mapbox GL access token.                                                              | Geospatial map selection and map snapshots   |
| ohsome (HeiGIT) | `OHSOME_API_KEY`      | No. Read only by the manager server, which sends it as a bearer token to `api.heigit.org`.                                                          | Road and footway geometry for ROI generation |

Because the Google Maps and Mapbox keys are visible to every user who can open a scene page, they cannot be kept secret. Treat them as identifiers that must be restricted at the provider, so that a copied key is of little use to anyone else.

### Google Maps

In the Google Cloud console, under **APIs & Services > Credentials**, edit the key and:

- **Application restrictions:** select _Websites_ (HTTP referrers) and add only the origins from which Scenescape is served, for example `https://scenescape.example.com/*`. Do not use `*` or broad wildcard domains.
- **API restrictions:** select _Restrict key_ and allow only the APIs Scenescape uses: Maps JavaScript API, Geocoding API (address search) and Maps Static API (map snapshots). The page requests the Places library but does not call it, so the Places API is not needed.
- **Quotas and budget:** under **APIs & Services > Quotas**, set daily per-API request caps that match the expected use. In **Billing > Budgets & alerts**, create a budget with alert thresholds (for example 50%, 90% and 100%).
- **Separate keys:** use a different key for each deployment, so that a key can be revoked without affecting other environments.

Scenescape sends `Referrer-Policy: strict-origin-when-cross-origin` on the scene create and update pages, the only pages that load the map SDKs, so the provider receives the origin (for example `https://scenescape.example.com/`) with each request and a referrer restriction can match it. All other pages keep Django's stricter `same-origin` default. If a reverse proxy in front of Scenescape sets its own `Referrer-Policy`, make sure it does not strip the referrer on these pages (for example `no-referrer` or `same-origin`), or the provider rejects the requests.

Restricting by HTTP referrer is not a strong authentication mechanism, because the `Referer` header can be forged by non-browser clients. Quotas and budget alerts are therefore the main protection against cost exposure.

### Mapbox

In the Mapbox account, under **Access tokens**:

- Use a **public** token (`pk.…`). Never configure a secret token (`sk.…`) in `MAPBOX_API_KEY`, because it would be exposed to the browser.
- **URL restrictions:** add only the origins of your Scenescape deployment, for example `https://scenescape.example.com/`. Mapbox matches the referrer sent by the browser, which Scenescape limits to the origin on the scene create and update pages (see the Google Maps section).
- **Scopes:** grant only the public scopes needed to render maps and styles. Do not enable any secret or write scopes.
- **Usage:** monitor usage on the Mapbox statistics page and set up alerts or contact Mapbox to apply account-level limits, as Mapbox bills on usage beyond the free tier.
- Create a separate token for each deployment.

### ohsome

The ohsome key is used only by the manager server and is not sent to the browser, but it still needs protection:

- Keep `OHSOME_API_KEY` in the server environment only. Do not log it, copy it to client-side code or share it between deployments.
- ohsome keys are issued per account at <https://account.heigit.org/> and cannot be restricted by referrer. Request the lowest rate-limit tier that satisfies your needs, and monitor usage in the HeiGIT account dashboard.
- Rotate the key on the HeiGIT account page if it is leaked, and restart the web container to apply the new value.

### Rotation

1. Create a new restricted key or token at the provider.
2. Update the keys in your deployment configuration or secret store, then reload the updated variables into the shell running Compose (for the external file example above: `set -a; . ~/scenescape-map-keys.env; set +a`). Apply them with `docker compose up -d web`.
3. Verify that map pages load, then delete the old key at the provider.
4. Rotate at least every 90 days, and immediately after a suspected leak, an administrator leaving, or unexplained usage spikes.

For more information, refer to your third-party provider’s documentation on securing API keys and best practices for web applications.

## 9: Upcoming security features

### Improved auditing and logging

​In a future update, Scenescape will have improved auditing/logging tools for better deployment observability, SIEM ingestion, etc.
