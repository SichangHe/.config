-- Markdown live preview in the browser, in sync with the cursor both ways.
return {
	{
		"SichangHe/mdbook_ls",
		build = "cargo build --release -p mdlp",
		cmd = { "MdlpPreview", "MdlpStop", "MdlpSync" },
		config = function(plugin)
			vim.opt.rtp:append(plugin.dir .. "/editors/nvim")
			require("mdlp").setup({ cmd = { plugin.dir .. "/target/release/mdlp" } })
		end,
	},
}
