-- Renders the Kong declarative config template from the environment (I1-13, ADR-06).
--
-- Usage: luajit render-config.lua <template> <output>
--
-- Every ${NAME} in the template is replaced by the value of the environment variable NAME,
-- written as a JSON string, which is also a valid YAML double-quoted scalar, so keys and PEM
-- blocks need no YAML quoting. A literal two-character "\n" in a value becomes a newline, so a
-- PEM key can be passed on one line. If any referenced variable is unset or empty the script
-- lists them on stderr, writes nothing and exits with status 1.
--
-- Plain LuaJIT on purpose: the kong:3.9.1 image ships luajit but neither envsubst nor cjson
-- on the LuaJIT path.

local template_path, output_path = arg[1], arg[2]
if not template_path or not output_path then
  io.stderr:write("usage: luajit render-config.lua <template> <output>\n")
  os.exit(2)
end

local function read_file(path)
  local file, err = io.open(path, "rb")
  if not file then
    io.stderr:write("render-config: cannot read template: ", tostring(err), "\n")
    os.exit(1)
  end
  local content = file:read("*a")
  file:close()
  return content
end

local function json_string(value)
  local escaped = value:gsub('[%c"\\]', function(char)
    if char == '"' then
      return '\\"'
    elseif char == "\\" then
      return "\\\\"
    elseif char == "\n" then
      return "\\n"
    elseif char == "\r" then
      return ""
    elseif char == "\t" then
      return "\\t"
    end
    return string.format("\\u%04x", char:byte())
  end)
  return '"' .. escaped .. '"'
end

local template = read_file(template_path)

local missing, seen = {}, {}
for name in template:gmatch("%${([A-Z_][A-Z0-9_]*)}") do
  local value = os.getenv(name)
  if (value == nil or value == "") and not seen[name] then
    missing[#missing + 1] = name
  end
  seen[name] = true
end

if template:find("%${[^}]*$") or template:find("%${[^A-Z_]") then
  io.stderr:write("render-config: malformed ${...} placeholder in ", template_path, "\n")
  os.exit(1)
end

if #missing > 0 then
  io.stderr:write(
    "render-config: required environment variables are not set: ",
    table.concat(missing, ", "),
    "\n"
  )
  os.exit(1)
end

local rendered = template:gsub("%${([A-Z_][A-Z0-9_]*)}", function(name)
  local value = os.getenv(name):gsub("\\n", "\n")
  return json_string(value)
end)

local file, err = io.open(output_path, "wb")
if not file then
  io.stderr:write("render-config: cannot write output: ", tostring(err), "\n")
  os.exit(1)
end
file:write(rendered)
file:close()
io.stderr:write("render-config: wrote ", output_path, "\n")
