-- Markdown live preview in the browser, in sync with the cursor both ways.
return {
	{
		"SichangHe/mdbook_ls",
		build = "cargo build --release -p mdlp",
		cmd = { "MdlpPreview", "MdlpStop", "MdlpSync" },
		config = function(plugin)
			vim.opt.rtp:append(plugin.dir .. "/editors/nvim")
			-- Slidev needs node, which may be only here; not on the global PATH, where Copilot would find it
			local path = vim.env.PATH .. ":" .. vim.fn.expand("~/.local/node/bin")
			require("mdlp").setup({ cmd = { "env", "PATH=" .. path, plugin.dir .. "/target/release/mdlp" } })
		end,
	},
}
