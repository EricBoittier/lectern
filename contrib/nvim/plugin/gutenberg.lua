-- Read texts inside Neovim with gutenberg-tui.
--   :Gutenberg [url|doi|arxiv]   open the reader in a new tab
--   :GutenbergHere               open the link, DOI or arXiv number under the cursor
-- Pressing e in the reader then opens the note file as a tab of this Neovim.
-- Set vim.g.gutenberg_command (a list) if gutenberg-tui is not on your PATH.

local function open(location)
  local command = vim.deepcopy(vim.g.gutenberg_command or { "gutenberg-tui" })
  if location and location ~= "" then
    table.insert(command, location)
  end
  vim.cmd("tabnew")
  local buffer = vim.api.nvim_get_current_buf()
  local options = {
    term = true,
    on_exit = function()
      if vim.api.nvim_buf_is_valid(buffer) then
        vim.api.nvim_buf_delete(buffer, { force = true })
      end
    end,
  }
  if vim.fn.has("nvim-0.11") == 1 then
    vim.fn.jobstart(command, options)
  else
    options.term = nil
    vim.fn.termopen(command, options)
  end
  vim.cmd("startinsert")
end

vim.api.nvim_create_user_command("Gutenberg", function(arguments)
  open(arguments.args)
end, { nargs = "?" })

vim.api.nvim_create_user_command("GutenbergHere", function()
  local word = vim.fn.expand("<cWORD>")
  open(word:match("https?://[^%s%)%]>\"']+") or word:gsub("^[%[%(<\"']+", ""):gsub("[%]%)>\"',.;]+$", ""))
end, {})
