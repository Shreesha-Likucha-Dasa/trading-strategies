package com.straddlelab.v31

import android.Manifest
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import com.straddlelab.v31.data.StorageHelper
import com.straddlelab.v31.ui.MainViewModel
import com.straddlelab.v31.ui.StraddleLabApp
import com.straddlelab.v31.ui.StraddleLabTheme

class MainActivity : ComponentActivity() {
    private val viewModel: MainViewModel by viewModels()

    private val legacyPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { _ ->
        viewModel.refreshPermissionAndLoad()
    }

    private val allFilesLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { _ ->
        viewModel.refreshPermissionAndLoad()
    }

    private val pickDbLauncher = registerForActivityResult(
        ActivityResultContracts.OpenDocument(),
    ) { uri ->
        if (uri != null) {
            viewModel.importDbFromUri(uri)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            StraddleLabTheme {
                StraddleLabApp(
                    vm = viewModel,
                    onGrantStoragePermission = {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                            allFilesLauncher.launch(StorageHelper.buildManageAllFilesIntent(this))
                        } else {
                            legacyPermLauncher.launch(Manifest.permission.READ_EXTERNAL_STORAGE)
                        }
                    },
                    onPickDbFile = {
                        pickDbLauncher.launch(arrayOf("*/*"))
                    },
                )
            }
        }
    }

    override fun onResume() {
        super.onResume()
        viewModel.refreshIfExternalChanged()
    }
}
