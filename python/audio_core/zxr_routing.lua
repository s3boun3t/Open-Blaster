-- SPDX-License-Identifier: GPL-2.0-only
-- User opt-in. The session manager still chooses the target.
local version = Core.get_properties ()["application.version"]
local minor, patch
if type (version) == "string" then
  minor, patch = version:match ("^0%.([56])%.([0-9]+)$")
end
if not patch or #patch > 9 or (#patch > 1 and patch:sub (1, 1) == "0") or
    (minor == "5" and tonumber (patch) < 13) then return end

-- The development builds of the 0.6 API still report a 0.5 version.
local streams = StreamLinkManager ~= nil
local has_common, common = pcall (require, "common-utils")
if not has_common or type (common) ~= "table" or type (common.parseBool) ~= "function" or
    type (common.parseParam) ~= "function" then return end
local utils
if streams then
  if type (StreamLinkManager.get_peers_count) ~= "function" or
      type (StreamLinkManager.iterate_peers) ~= "function" then return end
else
  local ok
  ok, utils = pcall (require, "linking-utils")
  if not ok or type (utils) ~= "table" or type (utils.get_flags) ~= "function" or
      type (utils.unwrap_select_target_event) ~= "function" or
      type (common.get_default_metadata_object) ~= "function" then return end
end
local pci = "pci-@PCI@"
local prefix = "alsa_output." .. pci:gsub(":", "_") .. "."
local pcm = { ["stereo-fallback"] = 0, ["direct-stereo"] = 1 }
local pending = {}
local function node_id (item)
  if streams then return tostring (item:get_node_bound_id ()) end
  return item.properties["node.id"]
end
local function explicit (source, item)
  local p = item.properties
  local md, group
  if streams then
    md = source:call ("get-object-manager", "metadata"):lookup {
      Constraint { "metadata.name", "=", "default" }
    }
    group = item:get_port_group ()
  else
    md = common.get_default_metadata_object ()
  end
  local id = node_id (item)
  return p["node.target"] or p["target.object"] or p["target.stream"] or not md or
    md:find (id, "target.object") or md:find (id, "target.node") or
    (group and md:find (id, "target.stream." .. group))
end
local function identify (source, p, replacement)
  local profile = p["device.profile.name"]
  local optical = replacement and profile == "optical_out"
  if p["media.class"] ~= "Audio/Sink" or not (pcm[profile] or optical) or
      p["node.name"] ~= prefix .. profile or p["device.api"] ~= "alsa" or
      p["alsa.id"] ~= "ZxR" or p["alsa.driver_name"] ~= "snd_hda_codec_creative_ae9" or
      (not optical and tonumber (p["alsa.device"]) ~= pcm[profile]) or
      p["api.alsa.pcm.stream"] ~= "playback" or common.parseBool (p["node.virtual"]) or
      not p["object.serial"] or not p["device.id"] then return end
  local devices = source:call ("get-object-manager", "device")
  local dev = devices:lookup { Constraint { "bound-id", "=", p["device.id"], type = "gobject" } }
  if not dev then return end
  local props = dev.properties
  if props["device.bus-path"] ~= pci or props["device.api"] ~= "alsa" or
      props["device.vendor.id"] ~= "0x1102" or props["device.product.id"] ~= "0x0012" or
      props["device.product.name"] ~= "Sound Blaster ZxR" or props["alsa.id"] ~= "ZxR" or
      props["alsa.driver_name"] ~= "snd_hda_codec_creative_ae9" or not props["object.serial"] or
      not props["api.alsa.card"] or p["alsa.card"] ~= props["api.alsa.card"] then return end
  local path = p["api.alsa.path"]
  if optical then
    if path ~= "iec958_zxr:ZxR" and path ~= "hw:" .. props["api.alsa.card"] .. ",4" then return end
  elseif path ~= "hw:" .. props["api.alsa.card"] .. "," .. pcm[profile] then return end
  return dev.properties["object.serial"], profile, dev
end
local function finish (id)
  local w = pending[id]
  if not w then return end
  pending[id] = nil
  if w.timer then w.timer:destroy () end
end
-- Never retarget a player. Only delay the normal selection, once per loss.
local function arm (source, si, sink, device)
  local p = si.properties
  if p["media.class"] ~= "Stream/Output/Audio" or not p["object.serial"] or
      explicit (source, si) or common.parseBool (p["node.dont-reconnect"]) or
      common.parseBool (p["node.dont-move"]) or pending[si.id] then return end
  local id = si.id
  local w = { serial = p["object.serial"], device = device, old = sink["object.serial"],
              node = node_id (si), card = sink["device.id"] }
  pending[id] = w
  -- Give the regular policy back control when the card does not return.
  w.timer = Core.timeout_add (600, function ()
    if pending[id] == w then
      w.timer = nil
      finish (id)
      source:call ("schedule-rescan", "linking")
    end
    return false
  end)
end
if streams then
  -- In 0.6 the active link is gone before stream-removed. Keep only the
  -- identity of a unique active peer, and consume it on link removal.
  local active = {}
  SimpleEventHook {
    name = "openblaster/zxr-stream-links",
    interests = { EventInterest {
      Constraint { "event.type", "c", "stream-link-added", "stream-link-removed" },
    } },
    execute = function (event)
      local link, source = event:get_subject (), event:get_source ()
      local player, monitor = link:get_output_stream ()
      local sink = link:get_input_stream ()
      if not player or not sink or monitor then return end
      local id = player.id
      if event:get_properties ()["event.type"] == "stream-link-added" then
        active[id] = nil
        local device = identify (source, sink.properties)
        if device and link:get_active_features () ~= 0 and
            StreamLinkManager.get_peers_count (player) == 1 then
          active[id] = { link = link, device = device }
        end
      else
        local previous = active[id]
        if not previous or previous.link ~= link then return end
        active[id] = nil
        if sink:get_node_bound_id () == Id.INVALID and player:get_node_bound_id () ~= Id.INVALID and
            StreamLinkManager.get_peers_count (player) == 0 then
          arm (source, player, sink.properties, previous.device)
        end
      end
    end
  }:register ()
  SimpleEventHook {
    name = "openblaster/zxr-stream-removed",
    interests = { EventInterest { Constraint { "event.type", "=", "stream-removed" } } },
    execute = function (event)
      local id = event:get_subject ().id
      active[id] = nil
      finish (id)
    end
  }:register ()
else
  SimpleEventHook {
    name = "openblaster/zxr-removal", before = "linking/linkable-removed",
    interests = { EventInterest {
      Constraint { "event.type", "=", "session-item-removed" },
      Constraint { "event.session-item.interface", "=", "linkable" },
    } },
    execute = function (event)
      local si, source = event:get_subject (), event:get_source ()
      finish (si.id)
      local device = identify (source, si.properties)
      if not device then return end
      local om = source:call ("get-object-manager", "session-item")
      local peers, multi = {}, {}
      for link in om:iterate { type = "SiLink" } do
        local out = link.properties:get_int ("out.item.id")
        if peers[out] then multi[out] = true end
        peers[out] = link
      end
      for player in om:iterate { type = "SiLinkable" } do
        local link = peers[player.id]
        if link and not multi[player.id] and link.properties:get_int ("in.item.id") == si.id and
           utils:get_flags (player.id).peer_id == si.id and
           (link:get_active_features () & Feature.SessionItem.ACTIVE) ~= 0 then
          arm (source, player, si.properties, device)
        end
      end
    end
  }:register ()
end
-- A selected peer (even a registered SiLink) is not evidence of active ports.
local function qualified (source, w, t)
  local device, profile, dev = identify (source, t, true)
  if device ~= w.device or t["device.id"] ~= w.card or
      tonumber (t["object.serial"]) <= tonumber (w.old) then return end
  -- Profile indices are assigned by the device, and may differ by installation.
  local combined = "output:stereo-fallback+output:optical_out+input:stereo-fallback"
  local expected = profile == "optical_out" and combined or "output:" .. profile .. "+input:stereo-fallback"
  local index, name
  for param in dev:iterate_params ("Profile") do
    local actual = common.parseParam (param, "Profile")
    if not actual or name or (actual.name ~= expected and
        not (profile == "stereo-fallback" and actual.name == combined)) then return end
    name, index = actual.name, actual.index
  end
  if not index then return end
  local found = false
  for param in dev:iterate_params ("EnumProfile") do
    local entry = common.parseParam (param, "EnumProfile")
    if entry and (entry.name == name or entry.index == index) then
      if found or entry.name ~= name or entry.index ~= index or entry.available == "no" then return end
      found = true
    end
  end
  if found then return profile end
end
local function confirm (source, id, w)
  if pending[id] ~= w then return end
  local items = source:call ("get-object-manager", streams and "stream" or "session-item")
  local player = items:lookup { Constraint { "id", "=", id, type = "gobject" } }
  local sink = items:lookup { Constraint { "id", "=", w.candidate, type = "gobject" } }
  if not player or not sink or player.properties["object.serial"] ~= w.serial or
     node_id (player) ~= w.node or sink.properties["object.serial"] ~= w.sink or
     node_id (sink) ~= w.input then return end
  if streams then
    if StreamLinkManager.get_peers_count (player) ~= 1 then return end
    for peer in StreamLinkManager.iterate_peers (player) do
      if peer.id ~= w.candidate then return end
    end
  elseif utils:get_flags (id).peer_id ~= w.candidate then return end
  if explicit (source, player) then finish (id) return end
  if not qualified (source, w, sink.properties) then return end
  local links = source:call ("get-object-manager", "link")
  local count, inputs, outputs = 0, {}, {}
  for link in links:iterate () do
    local p = link.properties
    if p["link.output.node"] == w.node and link["state"] == "active" then
      local a, b = p["link.output.port"], p["link.input.port"]
      if p["link.input.node"] ~= w.input or not a or not b or outputs[a] or inputs[b] then return end
      outputs[a], inputs[b] = true, true
      count = count + 1
    end
  end
  if count == 2 then
    finish (id)
  end
end
SimpleEventHook {
  name = "openblaster/zxr-active",
  interests = { EventInterest { Constraint { "event.type", "=", "link-added" } } },
  execute = function (event)
    local link, source = event:get_subject (), event:get_source ()
    local p = link.properties
    for id, w in pairs (pending) do
      if w.candidate and w.node == p["link.output.node"] and w.input == p["link.input.node"] then
        link:connect ("state-changed", function (_, _, state)
          if state == "active" then confirm (source, id, w) end
        end)
        if link["state"] == "active" then confirm (source, id, w) end
        return
      end
    end
  end
}:register ()
SimpleEventHook {
  name = "openblaster/zxr-wait", after = "linking/get-filter-from-target", before = streams and "linking/prepare-stream-link" or "linking/prepare-link",
  interests = { EventInterest { Constraint { "event.type", "=", "select-target" } } },
  execute = function (event)
    local source, si, p, flags, target
    if streams then
      source, si = event:get_source (), event:get_subject ()
      p, target = si.properties, event:get_data ("target")
      flags = { has_defined_target = event:get_data ("is-defined-target") }
      for peer in StreamLinkManager.iterate_peers (si) do
        flags.peer_id = peer.id
      end
    else
      local om
      source, om, si, p, flags, target = utils:unwrap_select_target_event (event)
    end
    local w = pending[si.id]
    if not w then return end
    if w.serial ~= p["object.serial"] or w.node ~= node_id (si) or explicit (source, si)
        or flags.has_defined_target or (flags.peer_id and flags.peer_id ~= w.candidate) then
      finish (si.id)
      return
    end
    if target and qualified (source, w, target.properties) then
      local t = target.properties
      w.candidate, w.sink, w.input = target.id, t["object.serial"], node_id (target)
      return
    end
    event:stop_processing ()
  end
}:register ()
