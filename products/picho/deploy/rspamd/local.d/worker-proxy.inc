# Internal Postfix milter endpoint. No host port is published.
bind_socket = "0.0.0.0:11332";
milter = yes;
timeout = 120s;

upstream "local" {
  default = yes;
  self_scan = yes;
}
